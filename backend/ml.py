"""CPU-only Russian sentiment and nearest-example complaint detection."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .model_files import FILES, MODEL_DIR, valid_file

EXAMPLES = Path(__file__).with_name("topic_examples.json")
# Change the pipeline revision when preprocessing or the decision rules change.
VERSION = "rubert-ru-v1-" + hashlib.sha256(
    EXAMPLES.read_bytes().replace(b"\r\n", b"\n") + "".join(digest for _, digest in FILES.values()).encode()
).hexdigest()[:12]
Sentiment = Literal["negative", "neutral", "positive"]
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
}
BATCH_SIZE = 16


@dataclass(frozen=True)
class Prediction:
    sentiment: Sentiment
    score: float
    topic: str | None = None
    evidence: str | None = None
    truncated: bool = False


def fragments(text: str) -> list[str]:
    parts = re.split(r"(?:[.!?;\n]+|,\s*(?:но|зато|однако|а)\s+)", text, flags=re.IGNORECASE)
    parts = [re.sub(r"^(?:Недостатки|Достоинства):\s*", "", s.strip(), flags=re.IGNORECASE) for s in parts]
    return [s for s in parts if len(s) >= 4]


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
        for name, limit in [("sentiment", 256), ("topics", 96)]:
            tokenizer = Tokenizer.from_file(str(directory / f"{name}.json"))
            tokenizer.enable_truncation(max_length=limit)
            tokenizer.enable_padding()
            session = ort.InferenceSession(str(directory / f"{name}.onnx"), opts, providers=["CPUExecutionProvider"])
            self.models[name] = (tokenizer, session)

        examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))
        self.categories = [*TOPICS, "other"]
        anchors = [s for key in self.categories for s in examples[key]]
        vectors, _ = self._encode(anchors)
        self.center = vectors.mean(axis=0)
        self.anchors = self._normalize(vectors - self.center)
        self.starts = np.cumsum([0] + [len(examples[key]) for key in self.categories[:-1]])

    def _infer(self, name, texts):
        tokenizer, session = self.models[name]
        encodings = tokenizer.encode_batch(texts)
        arrays = {
            key: self.np.array([getattr(e, field) for e in encodings], dtype=self.np.int64)
            for key, field in [("input_ids", "ids"), ("attention_mask", "attention_mask"), ("token_type_ids", "type_ids")]
        }
        return session.run(None, arrays)[0], encodings

    def _normalize(self, x):
        return x / self.np.maximum(self.np.linalg.norm(x, axis=1, keepdims=True), 1e-8)

    def _encode(self, texts):
        batches = []
        truncated = []
        for start in range(0, len(texts), BATCH_SIZE):
            hidden, tokens = self._infer("topics", texts[start:start + BATCH_SIZE])
            truncated.extend(bool(t.overflowing) for t in tokens)
            # Combine the global CLS embedding and token pooling, ignoring padding.
            mask = self.np.array([t.attention_mask for t in tokens], dtype=self.np.float32)
            pooled = self.np.einsum("bt,btd->bd", mask, hidden)
            batches.append(self.np.hstack([0.7 * self._normalize(hidden[:, 0, :]), self._normalize(pooled)]))
        return self.np.vstack(batches), truncated

    def _candidates(self, phrases):
        # Compare with examples of each issue and a rejection class.
        embeddings, truncated = self._encode(phrases)
        vectors = self._normalize(embeddings - self.center)
        similarities = vectors @ self.anchors.T
        best_per_topic = self.np.maximum.reduceat(similarities, self.starts, axis=1)
        for scores, shortened in zip(best_per_topic, truncated, strict=True):
            second, first = scores.argsort()[-2:]
            category = self.categories[first]
            margin = float(scores[first] - scores[second])
            if category != "other" and scores[first] >= 0.39 and margin >= 0.06:
                yield category, float(scores[first]) + margin, shortened
            else:
                yield None, 0.0, shortened

    def predict(self, texts: list[str]) -> list[Prediction]:
        if not texts:
            return []
        np = self.np
        limited = [s[:8000] for s in texts]
        # Dynamic int8 scales depend on the batch. Keep preview and import identical.
        outputs = [self._infer("sentiment", [text]) for text in limited]
        logits = np.vstack([output for output, _ in outputs])
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        probs /= probs.sum(axis=1, keepdims=True)
        pieces = [fragments(s) for s in limited]
        selected = [parts if len(parts) <= 6 else parts[:3] + parts[-3:] for parts in pieces]
        phrases = list(dict.fromkeys(part[:240] for parts in selected for part in parts))
        matches = dict(zip(phrases, self._candidates(phrases), strict=True)) if phrases else {}
        predictions = []
        for i, parts in enumerate(selected):
            label = int(probs[i].argmax())
            shortened = len(texts[i]) > 8000 or bool(outputs[i][1][0].overflowing) or len(pieces[i]) > 6
            topic, evidence, best = None, None, 0
            for part in parts:
                category, strength, overflow = matches[part[:240]]
                shortened = shortened or len(part) > 240 or overflow
                if strength > best:
                    topic, evidence, best = category, part[:240], strength
            predictions.append(Prediction(LABELS[label], round(float(probs[i, label]), 4), topic, evidence, shortened))
        return predictions
