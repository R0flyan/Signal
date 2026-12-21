"""CPU-only Russian sentiment and nearest-example complaint detection."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .model_files import FILES, MODEL_DIR, valid_file

EXAMPLES = Path(__file__).with_name("topic_examples.json")
# Change the pipeline revision when preprocessing or the decision rules change.
VERSION = "rubert-ru-v2-" + hashlib.sha256(
    EXAMPLES.read_bytes().replace(b"\r\n", b"\n") + "".join(digest for _, digest in FILES.values()).encode()
).hexdigest()[:12]
Sentiment = Literal["negative", "neutral", "positive", "mixed"]
Engine = Literal["rubert", "qwen"]
LABELS: tuple[Sentiment, ...] = ("negative", "neutral", "positive")
TOPICS = {
    "packaging": "Повреждённая упаковка",
    "delivery": "Задержка доставки",
    "missing": "Неполный комплект",
    "wrong_item": "Несоответствие заказу",
    "defect": "Дефект или поломка",
    "leak": "Протечка",
    "odor": "Неприятный запах",
    "fit": "Посадка и размер",
    "usability": "Неудобство в использовании",
    "care": "Сложности с уходом",
}
BATCH_SIZE = 16


@dataclass(frozen=True)
class Prediction:
    sentiment: Sentiment
    score: float | None
    issues: dict[str, str] = field(default_factory=dict)
    truncated: bool = False

    @property
    def topic(self) -> str | None:
        return next(iter(self.issues), None)

    @property
    def evidence(self) -> str | None:
        return next(iter(self.issues.values()), None)

    def as_dict(self) -> dict:
        # Keep the strongest match available to clients of the original API.
        return {"sentiment": self.sentiment, "score": self.score, "issues": self.issues,
                "topic": self.topic, "evidence": self.evidence, "truncated": self.truncated}


def fragments(text: str) -> list[str]:
    parts = re.split(r"[.!?;…\n]+|,\s*а\s+|(?:,\s*|\s)(?:но|зато|однако)\s+", text, flags=re.IGNORECASE)
    phrases = []
    for part in parts:
        part = re.sub(r"^(?:Недостатки|Достоинства):\s*", "", part.strip(), flags=re.IGNORECASE)
        # Isolate clauses in run-on sentences before falling back to token windows.
        clauses = re.split(r",\s+|\s[—–-]\s+|(?<=[а-яё])\s+(?=[А-ЯЁ][а-яё])", part) if len(part) > 160 else [part]
        phrases.extend(clause.strip() for clause in clauses if clause.strip())
    return phrases


class LocalModel:
    def __init__(self, directory: Path = MODEL_DIR):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        if not all(valid_file(directory / name, digest) for name, (_, digest) in FILES.items()):
            raise ValueError("Invalid local model files")
        self.np = np
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.models = {}
        for name, limit, overlap in [("sentiment", 256, 0), ("topics", 48, 12)]:
            tokenizer = Tokenizer.from_file(str(directory / f"{name}.json"))
            tokenizer.enable_truncation(max_length=limit, stride=overlap)
            tokenizer.no_padding()
            session = ort.InferenceSession(str(directory / f"{name}.onnx"), opts, providers=["CPUExecutionProvider"])
            self.models[name] = (tokenizer, session)

        examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))
        self.categories = [*TOPICS, "other"]
        anchors = [s for key in self.categories for s in examples[key]]
        vectors = self._encode(self.models["topics"][0].encode_batch(anchors))
        self.center = vectors.mean(axis=0)
        self.anchors = self._normalize(vectors - self.center)
        self.starts = np.cumsum([0] + [len(examples[key]) for key in self.categories[:-1]])

    def _infer(self, name, encodings):
        _, session = self.models[name]
        width = max(len(e) for e in encodings)
        for encoding in encodings:
            encoding.pad(width)
        arrays = {
            key: self.np.array([getattr(e, field) for e in encodings], dtype=self.np.int64)
            for key, field in [("input_ids", "ids"), ("attention_mask", "attention_mask"), ("token_type_ids", "type_ids")]
        }
        return session.run(None, arrays)[0]

    def _normalize(self, x):
        return x / self.np.maximum(self.np.linalg.norm(x, axis=1, keepdims=True), 1e-8)

    def _encode(self, encodings):
        batches = []
        for start in range(0, len(encodings), BATCH_SIZE):
            tokens = encodings[start:start + BATCH_SIZE]
            hidden = self._infer("topics", tokens)
            # Combine the global CLS embedding and token pooling, ignoring padding.
            mask = self.np.array([t.attention_mask for t in tokens], dtype=self.np.float32)
            pooled = self.np.einsum("bt,btd->bd", mask, hidden)
            batches.append(self.np.hstack([0.7 * self._normalize(hidden[:, 0, :]), self._normalize(pooled)]))
        return self.np.vstack(batches)

    def _candidates(self, encodings):
        # Compare with examples of each issue and a rejection class.
        vectors = self._normalize(self._encode(encodings) - self.center)
        similarities = vectors @ self.anchors.T
        best_per_topic = self.np.maximum.reduceat(similarities, self.starts, axis=1)
        for scores in best_per_topic:
            second, first = scores.argsort()[-2:]
            category = self.categories[first]
            margin = float(scores[first] - scores[second])
            if category != "other" and scores[first] >= 0.39 and margin >= 0.06:
                yield category, float(scores[first]) + margin
            else:
                yield None, 0.0

    def _sentiment(self, text: str) -> tuple[Sentiment, float]:
        np = self.np
        first = self.models["sentiment"][0].encode(text)
        windows = [first, *first.overflowing]
        # Dynamic int8 scales depend on the batch. Run each window independently.
        logits = np.vstack([self._infer("sentiment", [window]) for window in windows])
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs /= probs.sum(axis=1, keepdims=True)
        # Exclude CLS and SEP so a short final window gets its actual weight.
        combined = np.average(probs, axis=0, weights=[max(1, len(w) - 2) for w in windows])
        label = int(combined.argmax())
        return LABELS[label], round(float(combined[label]), 4)

    def _matches(self, phrases: list[str]):
        matches = {part: [] for part in phrases}
        windows, sources = [], []
        tokenizer = self.models["topics"][0]
        for part in phrases:
            first = tokenizer.encode(part)
            for window in (first, *first.overflowing):
                if len(window) <= 2:
                    continue
                # Token offsets refer to the original string, even after normalization.
                quote = part[window.offsets[1][0]:window.offsets[-2][1]]
                windows.append(window)
                sources.append((part, quote))
        if windows:
            for (part, quote), (topic, strength) in zip(sources, self._candidates(windows), strict=True):
                if topic:
                    matches[part].append((topic, strength, quote))
        return matches

    def predict(self, texts: list[str]) -> list[Prediction]:
        pieces = [fragments(text) for text in texts]
        phrases = list(dict.fromkeys(part for parts in pieces for part in parts))
        matches = self._matches(phrases)
        predictions = []
        for text, parts in zip(texts, pieces, strict=True):
            candidates = [m for part in parts for m in matches[part]]
            issues = {}
            for topic, _, quote in sorted(candidates, key=lambda match: -match[1]):
                issues.setdefault(topic, quote)
            predictions.append(Prediction(*self._sentiment(text), issues))
        return predictions
