import socket
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from .app import PREVIEW_LIMIT, create_app
from .marketplaces import Review
from .ml import Prediction
from .model_files import FILES, MODEL_DIR
from .storage import Storage


API = "/api/v1"
WRITE = {"X-Signal-Request": "1"}
SAMPLE = "Отличная кружка, но течёт из-под крышки."


def wait_for_analysis(client):
    deadline = monotonic() + 15
    while monotonic() < deadline:
        summary = client.get(f"{API}/analysis").json()
        if summary["status"] != "running":
            return summary
        sleep(0.02)
    raise AssertionError("Analysis did not finish")


def review(text, key="1", rating=5):
    return Review(key, "101", "Кружка", rating, text, "2026-10-25T08:30:00+00:00")


class AnalysisTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.store = Storage(self.path)
        self.model_dir = self.path / "models"

    def client(self, transport=None):
        return TestClient(create_app(self.path, transport=transport, model_dir=self.model_dir),
                          base_url="http://127.0.0.1:8000")

    def test_missing_models_and_validation(self):
        self.store.save_import("wb", [review(SAMPLE), review(" \n ", "2")], False, ("fake", None))
        with self.client() as c:
            summary = c.get(f"{API}/analysis").json()
            self.assertEqual((summary["status"], summary["pending"], summary["skipped"]), ("unavailable", 1, 1))
            self.assertEqual(c.get(f"{API}/reviews").json()["total"], 2)
            url = f"{API}/analysis/preview"
            self.assertEqual(c.post(url, json={"text": SAMPLE}).status_code, 403)
            self.assertEqual(c.post(url, headers=WRITE, json={"text": SAMPLE}).status_code, 503)
            self.assertEqual(summary["preview_limit"], PREVIEW_LIMIT)
            for value in [" \n", "а" * (PREVIEW_LIMIT + 1)]:
                self.assertEqual(c.post(url, headers=WRITE, json={"text": value}).status_code, 422)
            self.assertEqual(c.post(f"{API}/analysis/run", headers=WRITE).status_code, 503)
            self.assertEqual(c.get(f"{API}/reviews?topic=unknown").status_code, 422)
            self.assertEqual(c.get(f"{API}/reviews?sentiment=unknown").status_code, 422)

    def test_cache_survives_restart_but_invalidates_on_text_or_version_change(self):
        for market in ("wb", "ozon"):
            self.store.save_import(market, [review(SAMPLE)], False, ("fake", None))
        old = self.store.pending_analysis()
        result = Prediction("positive", .85, {"leak": "течёт из-под крышки"})
        self.store.save_analysis(old, [result, result])
        db = Storage(self.path)
        db.save_import("wb", [review(SAMPLE, rating=1)], False)
        self.assertEqual(db.pending_analysis(), [])
        self.assertEqual(db.analysis_summary(None)["issues_with_high_rating"], 1)
        self.assertEqual(db.analysis_summary("wb")["low_ratings"], 1)
        db.save_import("wb", [review("Исправление")], True)
        self.assertEqual(db.analysis_summary(None)["pending"], 1)
        self.assertTrue(db.analysis_summary("wb")["partial"])
        self.assertEqual(db.analysis_summary("ozon")["topics"]["leak"], 1)
        with db.connection() as conn:
            conn.execute("UPDATE review_analysis SET version = 'old'")
        self.assertEqual(len(db.pending_analysis()), 2)
        db.disconnect("ozon")
        db.save_analysis(old, [result, result])
        with db.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM review_analysis").fetchone()[0], 0)
        self.assertEqual(db.pending_analysis()[0]["text"], "Исправление")

    def test_many_topics_count_one_review_and_follow_the_current_version(self):
        body = "Доставка задерживается. Крышка протекает. Клапан течёт."
        self.store.save_import("wb", [review(body)], False, ("fake", None))
        rows = self.store.pending_analysis()
        issues = {"delivery": "Доставка задерживается", "leak": "Клапан течёт"}
        self.store.save_analysis(rows, [Prediction("neutral", .76, issues)])
        summary = self.store.analysis_summary(None)
        self.assertEqual((summary["total"], summary["analyzed"], summary["issues_with_high_rating"]), (1, 1, 1))
        self.assertEqual(summary["sentiments"]["neutral"], 1)
        for key in issues:
            self.assertEqual(summary["topics"][key], 1)
            page = self.store.list_reviews("wb", "", 5, 12, 0, "neutral", key)
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["analysis"]["issues"], issues)
        with self.store.connection() as conn:
            conn.execute("UPDATE review_analysis SET version = 'old'")
        self.assertEqual(sum(self.store.analysis_summary(None)["topics"].values()), 0)
        self.assertEqual(self.store.list_reviews(None, "", None, 12, 0, topic="leak")["total"], 0)
        self.store.save_analysis(rows, [Prediction("neutral", .8, {"leak": "Клапан течёт"})])
        self.assertEqual(self.store.analysis_summary(None)["topics"]["delivery"], 0)
        self.store.save_import("wb", [review("Хороший товар")], False)
        self.store.save_analysis(rows, [Prediction("neutral", .75, issues)])
        with self.store.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM review_issues").fetchone()[0], 0)

    def test_background_import_sync_and_retry(self):
        text = "Первый текст"

        def reply(_request):
            return httpx.Response(200, json={"reviews": [
                {"id": "1", "text": text, "rating": 5, "published_at": "2026-10-25T08:30:00Z", "sku": 321},
                {"id": "2", "text": "", "rating": 2, "published_at": "2026-10-25T08:30:00Z", "sku": 321},
            ], "has_next": False})

        self.model_dir.mkdir()
        for name in FILES:
            (self.model_dir / name).touch()
        with patch("backend.analysis.LocalModel") as factory, self.client(httpx.MockTransport(reply)) as c:
            model = factory.return_value
            model.predict.return_value = [Prediction("negative", .89, {"delivery": text})]
            url = f"{API}/connections/ozon"
            r = c.put(url, headers=WRITE, json={"api_key": "fake", "client_id": "1"})
            self.assertEqual(r.status_code, 200)
            summary = wait_for_analysis(c)
            self.assertEqual((summary["total"], summary["analyzed"], summary["skipped"]), (2, 1, 1))
            model.predict.assert_called_once_with([text])
            page = c.get(f"{API}/reviews?topic=delivery&rating=5&sentiment=negative&marketplace=ozon").json()
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["items"][0]["analysis"]["evidence"], text)
            self.assertEqual(c.get(f"{API}/reviews?topic=delivery&marketplace=wb").json()["total"], 0)
            self.assertEqual(c.post(url + "/sync", headers=WRITE).status_code, 200)
            wait_for_analysis(c)
            self.assertEqual(model.predict.call_count, 1)
            text = "Исправленный отзыв"
            model.predict.side_effect = ValueError(text)
            with self.assertLogs("backend.analysis", level="ERROR") as logged:
                self.assertEqual(c.post(url + "/sync", headers=WRITE).status_code, 200)
                self.assertEqual(wait_for_analysis(c)["status"], "error")
            self.assertNotIn(text, "".join(logged.output))
            self.assertEqual(c.get(f"{API}/reviews?topic=delivery").json()["total"], 0)
            model.predict.side_effect = None
            model.predict.return_value = [Prediction("neutral", .91)]
            self.assertEqual(c.post(f"{API}/analysis/run", headers=WRITE).status_code, 202)
            self.assertEqual(wait_for_analysis(c)["sentiments"]["neutral"], 1)
            self.assertEqual(c.delete(url, headers=WRITE).status_code, 204)
            self.assertEqual(c.get(f"{API}/analysis").json()["total"], 0)

    @skipUnless(all((MODEL_DIR / name).is_file() for name in FILES)
                and find_spec("onnxruntime") and find_spec("tokenizers"), "run npm run setup:ml first")
    def test_real_models_offline_preview_and_existing_database(self):
        self.model_dir = MODEL_DIR
        texts = [SAMPLE, "Ужасный товар. Перестал работать через день.", "На упаковке указан артикул 45678.",
                 "Доставка опоздала на неделю", "Всё отлично, всем рекомендую!", "Ничего не течёт!"]
        self.store.save_import("wb", [review(s, str(i)) for i, s in enumerate(texts)], False, ("fake", None))
        original_connect = socket.socket.connect

        def local_only(sock, address):
            # Windows asyncio creates its socketpair via loopback.
            self.assertIn(address[0], ("127.0.0.1", "::1"))
            return original_connect(sock, address)

        with patch("socket.socket.connect", local_only), self.client() as c:
            summary = wait_for_analysis(c)
            self.assertEqual((summary["status"], summary["analyzed"]), ("ready", len(texts)))
            items = c.get(f"{API}/reviews").json()["items"]
            results = [r["analysis"] for r in items]
            self.assertEqual([r["sentiment"] for r in results[:3]], ["positive", "negative", "neutral"])
            self.assertEqual([r["topic"] for r in results], ["leak", "defect", None, "delivery", None, None])
            for item in items:
                result = item["analysis"]
                self.assertTrue(0 <= result["score"] <= 1)
                if result["topic"]:
                    self.assertIn(result["evidence"], item["text"])
            preview = c.post(f"{API}/analysis/preview", headers=WRITE, json={"text": SAMPLE})
            self.assertEqual(preview.json(), results[0])
            self.assertEqual(c.get(f"{API}/analysis").json(), summary)

    @skipUnless(all((MODEL_DIR / name).is_file() for name in FILES)
                and find_spec("onnxruntime") and find_spec("tokenizers"), "run npm run setup:ml first")
    def test_long_reviews_preview_and_import(self):
        self.model_dir = MODEL_DIR
        text = ("Всю неделю пользуюсь термосом. Тепло держит хорошо, даже вечером. Упаковка целая. "
                "Привезли вовремя. Есть замечания. Крышка открывается с трудом. "
                "Уплотнитель очень долго сохнет. Красивый цвет. Спасибо продавцу. Беру уже второй раз.")
        beyond_limit = "Всё нормально. " * 600 + "Крышка протекает. Клапан течёт."
        # A long sentence without punctuation needs several windows in both models.
        dense = "и " * 300 + "Крышка протекает"
        self.store.save_import("ozon", [review(text), review(beyond_limit, "2"), review(dense, "3")],
                               False, ("fake", "1"))
        with self.client() as c:
            summary = wait_for_analysis(c)
            self.assertEqual((summary["analyzed"], summary["topics"]["care"], summary["topics"]["usability"]),
                             (3, 1, 1))
            items = c.get(f"{API}/reviews").json()["items"]
            for item in items:
                preview = c.post(f"{API}/analysis/preview", headers=WRITE, json={"text": item["text"]})
                self.assertEqual(preview.status_code, 200)
                self.assertFalse(preview.json()["truncated"])
                self.assertEqual(item["analysis"], preview.json())
                for quote in preview.json()["issues"].values():
                    self.assertIn(quote, item["text"])
            self.assertEqual(items[0]["analysis"]["issues"], {
                "usability": "Крышка открывается с трудом", "care": "Уплотнитель очень долго сохнет"})
            self.assertIn("leak", items[1]["analysis"]["issues"])
            self.assertEqual(items[2]["analysis"]["issues"], {"leak": "Крышка протекает"})
            self.assertEqual(summary["topics"]["leak"], 2)
            self.assertEqual(c.get(f"{API}/analysis").json(), summary)
            # The first window alone is positive. Later windows must change the result.
            opposite = "Прекрасный товар. " * 30 + "Ужасный товар. " * 115
            result = c.post(f"{API}/analysis/preview", headers=WRITE, json={"text": opposite}).json()
            self.assertEqual(result["sentiment"], "negative")
            self.assertFalse(result["truncated"])
