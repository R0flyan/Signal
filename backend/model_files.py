"""Only the explicit setup command downloads weights. Inference uses verified local files."""

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

MODEL_DIR = Path(__file__).resolve().parents[1] / ".signal-models"
SENTIMENT = "onnx-community/rubert-tiny-sentiment-balanced-ONNX/resolve/822213a162cb33e1ed632625a4433d327f0d6e10"
TOPICS = "KvaytG/rubert-tiny2-onnx/resolve/65e69cfeca9af1a4e77341b3ef9bda32905c56c3"
FILES = {
    "sentiment.json": (f"{SENTIMENT}/tokenizer.json", "064a132db204e46351abb4c3acb9da22fc4a837390be3b87877e79212e10dffa"),
    "sentiment.onnx": (f"{SENTIMENT}/onnx/model_int8.onnx", "a824418c57cca8ee64b6ed883d8c2623a5fb3e9b62ea714490b7aab85b60ab8a"),
    "topics.json": (f"{TOPICS}/tokenizer.json", "139995a730139fb2158226e69c5879159c020a71c33c87d65124914663f618ad"),
    "topics.onnx": (f"{TOPICS}/model.onnx", "2f87ad9bbe40176252518266caa10fe5e1acab74da95288cfb7cb078f5773c06"),
}


def valid_file(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def install(directory: Path = MODEL_DIR):
    directory.mkdir(exist_ok=True, parents=True)
    for name, (source, expected) in FILES.items():
        target = directory / name
        if valid_file(target, expected):
            continue
        print(f"Downloading {name}...", flush=True)
        stream = NamedTemporaryFile(dir=directory, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                with httpx.stream("GET", f"https://huggingface.co/{source}", follow_redirects=True, timeout=90) as response:
                    response.raise_for_status()
                    for block in response.iter_bytes(1024 * 1024):
                        stream.write(block)
            if not valid_file(temporary, expected):
                raise ValueError(f"SHA-256 mismatch for {name}")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    print("RuBERT models verified. Run npm start.")


if __name__ == "__main__":
    install()
