import asyncio
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, PropertyMock, patch

from fastapi.testclient import TestClient

from .analysis import DeepAnalysis
from .app import create_app
from .llm import Qwen, chunks, combine, parse_answer
from .ml import VERSION, Prediction
from .model_files import MODEL_DIR
from .storage import Storage
from .test_analysis import API, SAMPLE, WRITE, review


class QwenTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.store = Storage(self.path)

    def client(self, models=None):
        return TestClient(create_app(self.path, model_dir=models or self.path / "models"),
                          base_url="http://127.0.0.1:8000")

    def test_confidence_uses_only_sentiment_tokens(self):
        prefix = '{"sentiment": "'
        tail = '", "issues": []}'
        raw = prefix + "mixed" + tail
        tokens = [{"token": prefix, "logprob": -2}, {"token": "mix", "logprob": math.log(.9)},
                  {"token": "ed", "logprob": math.log(.8)}, {"token": tail, "logprob": -4}]
        def score(items):
            return parse_answer(raw, ["Текст"], logprobs={"content": items}).score

        self.assertAlmostEqual(score(tokens), .72)
        self.assertIsNone(score(tokens[:2]))
        self.assertIsNone(score([{"token": prefix + "mixed", "logprob": -.2}]))
        self.assertIsNone(score([tokens[0], {"token": "other", "logprob": -.2}]))
        for bad in (None, True, "0.9", float("nan"), -math.inf, .1, -9999):
            self.assertIsNone(score([tokens[0], {"token": "mixed", "logprob": bad}]))

    def test_confidence_for_consistent_and_conflicting_parts(self):
        first = (300, Prediction("mixed", .9))
        self.assertAlmostEqual(combine([first, (100, Prediction("mixed", .7))]).score, .85)
        self.assertIsNone(combine([first, (100, Prediction("mixed", None))]).score)
        self.assertIsNone(combine([first, (100, Prediction("neutral", .8))]).score)
        merged = combine([(100, Prediction("positive", .99)), (100, Prediction("negative", .98))])
        self.assertEqual((merged.sentiment, merged.score), ("mixed", None))

    def test_only_known_topics_and_original_evidence(self):
        parts = ["Всё нравится.", "Не протекла.", "Кнопка слишком тугая."]
        item = {"topic": "usability", "id": 3}
        output = parse_answer(json.dumps({"sentiment": "mixed", "issues": [item, item]}), parts)
        self.assertEqual(output.issues, {"usability": parts[2]})
        self.assertIsNone(output.score)
        for bad in [{"topic": "invented", "id": 1}, {"topic": "leak", "id": 0},
                    {"topic": "leak", "id": 4}, {**item, "quote": "fake"}, {**item, "id": True}]:
            with self.assertRaises(ValueError):
                parse_answer(json.dumps({"sentiment": "positive", "issues": [bad]}), parts)

    def test_long_text_keeps_middle_and_end(self):
        text = "А" * 8000 + ". Середина. " + "👍" * 10000 + ". Кнопка тугая."
        groups = list(chunks(text))
        self.assertGreater(len(groups), 2)
        self.assertTrue(all(len(json.dumps(group, ensure_ascii=False).encode()) < 6000 for group in groups))
        self.assertEqual("".join(p for group in groups for p in group).replace(" ", ""), text.replace(" ", ""))
        merged = combine([(500, Prediction("positive", None)), (50, Prediction("negative", None, {"odor": "Запах"}))])
        self.assertEqual((merged.sentiment, merged.topic, merged.score), ("mixed", "odor", None))

    def test_missing_llm_does_not_fall_back_or_expose_text(self):
        with self.client() as c:
            url = f"{API}/analysis/preview"
            self.assertFalse(c.get(f"{API}/analysis").json()["qwen_installed"])
            self.assertEqual(c.post(url, headers=WRITE, json={"engine": "remote", "text": SAMPLE}).status_code, 422)
            self.assertEqual(c.post(url, json={"engine": "qwen", "text": SAMPLE}).status_code, 403)
            result = c.post(url, headers=WRITE, json={"engine": "qwen", "text": SAMPLE})
            self.assertEqual(result.status_code, 503)
            self.assertNotIn(SAMPLE, result.text)
            self.assertEqual(c.post(f"{API}/analysis/run?engine=qwen", headers=WRITE).status_code, 503)
            self.assertEqual(c.get(f"{API}/reviews?engine=other").status_code, 422)

    def test_two_engines_independent_through_update_and_delete(self):
        self.store.save_import("wb", [review(SAMPLE)], False, ("fake", None))
        rows = self.store.pending_analysis()
        self.store.save_analysis(rows, [Prediction("positive", .81, {"defect": "кружка"})])
        prediction = Prediction("mixed", .875, {"leak": "течёт из-под крышки."})
        with patch.object(Qwen, "installed", new_callable=PropertyMock, return_value=True), \
             patch.object(Qwen, "predict", new_callable=AsyncMock, return_value=prediction) as mock, self.client() as c:
            url = f"{API}/analysis"
            self.assertEqual(c.get(url + "?engine=qwen").json()["pending"], 1)
            mock.assert_not_called()
            check = c.post(url + "/preview", headers=WRITE, json={"engine": "qwen", "text": SAMPLE})
            self.assertEqual(check.json(), prediction.as_dict())
            self.assertEqual(c.get(url + "?engine=qwen").json()["pending"], 1)
            self.assertEqual(c.post(url + "/run?engine=qwen", headers=WRITE).status_code, 202)
            deadline = monotonic() + 5
            while (summary := c.get(url + "?engine=qwen").json())["status"] == "running" and monotonic() < deadline:
                sleep(.01)
            self.assertEqual(summary["sentiments"]["mixed"], 1)
            self.assertEqual(summary["topics"]["defect"], 0)
            self.assertEqual(c.get(url).json()["topics"]["defect"], 1)
            page = c.get(f"{API}/reviews?engine=qwen&topic=leak&sentiment=mixed").json()
            self.assertEqual(page["items"][0]["analysis"], prediction.as_dict())
            self.assertEqual(c.get(f"{API}/reviews?topic=leak").json()["total"], 0)
            self.assertEqual(c.get(f"{API}/reviews?engine=qwen&topic=defect").json()["total"], 0)
        self.store.save_import("wb", [review("Обновление")], False)
        self.store.save_analysis(rows, [prediction], "qwen")
        for engine in ("rubert", "qwen"):
            self.assertEqual(self.store.analysis_summary(None, engine)["pending"], 1)
            self.store.save_analysis(self.store.pending_analysis(engine), [Prediction("neutral", .9, {"care": "Обновление"})], engine)
        self.store.disconnect("wb")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM review_issues").fetchone()[0], 0)

    def test_migration_of_original_cache(self):
        self.store.save_import("wb", [review(SAMPLE)], False, ("fake", None))
        with self.store.connection() as db:
            db.executescript("""
                DROP TRIGGER invalidate_analysis;
                DROP TABLE review_issues;
                DROP TABLE review_analysis;
                CREATE TABLE review_analysis (marketplace, external_id, version, sentiment, score REAL NOT NULL,
                    topic, evidence, truncated, PRIMARY KEY (marketplace, external_id));
                CREATE TABLE review_issues (marketplace, external_id, topic, evidence,
                    FOREIGN KEY (marketplace, external_id) REFERENCES review_analysis(marketplace, external_id));
            """)
            db.execute("INSERT INTO review_analysis VALUES ('wb','1',?,'positive',.91,'leak','течёт',0)", (VERSION,))
            db.execute("INSERT INTO review_issues VALUES ('wb','1','leak','течёт')")
        db = Storage(self.path)
        self.assertEqual(db.pending_analysis(), [])
        self.assertEqual(db.analysis_summary(None)["topics"]["leak"], 1)
        self.assertEqual(db.analysis_summary(None, "qwen")["pending"], 1)
        with db.connection() as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_pause_resume_and_failure_keep_progress(self):
        self.store.save_import("wb", [review("Один"), review("Два", "2")], False, ("fake", None))

        async def run():
            worker = DeepAnalysis(self.store, self.path)

            async def pause(_text):
                worker.paused = True
                return Prediction("neutral", None)

            with patch.object(Qwen, "installed", new_callable=PropertyMock, return_value=True), \
                 patch.object(worker.model, "predict", new_callable=AsyncMock) as mock:
                mock.side_effect = pause
                worker.start()
                await worker.task
                self.assertEqual(self.store.analysis_summary(None, "qwen")["analyzed"], 1)
                mock.side_effect = ValueError("private text")
                with self.assertLogs("backend.analysis") as logged:
                    worker.start()
                    await worker.task
                self.assertNotIn("private text", "".join(logged.output))
                self.assertEqual(worker.status, "error")
                mock.side_effect = None
                mock.return_value = Prediction("negative", None)
                worker.start()
                await worker.task
                self.assertEqual(self.store.analysis_summary(None, "qwen")["analyzed"], 2)
                self.assertEqual(self.store.analysis_summary(None)["pending"], 2)
                await worker.close()

        asyncio.run(run())

    @skipUnless(Qwen(MODEL_DIR).installed, "run npm run setup:llm first")
    def test_real_qwen_local_preview(self):
        text = ("Корпус отличный, не люфтит. В рюкзаке ни разу не протекла. "
                "Кнопка очень тугая. По краям появились глубокие сколы. Дно трудно мыть, нужен ёршик.")
        with self.client(MODEL_DIR) as c:
            response = c.post(f"{API}/analysis/preview", headers=WRITE, json={"engine": "qwen", "text": text})
            self.assertEqual(response.status_code, 200)
            result = response.json()
            self.assertTrue(0 < result["score"] <= 1)
            self.assertTrue(result["issues"])
            self.assertFalse({"packaging", "leak"} & set(result["issues"]))
            self.assertTrue(all(quote in text for quote in result["issues"].values()))
            self.assertEqual(c.get(f"{API}/analysis?engine=qwen").json()["total"], 0)
