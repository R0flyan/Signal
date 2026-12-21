"""Explicit, resumable setup for the optional local Qwen model."""

import hashlib
import os
import platform
import shutil
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

import httpx

from .model_files import MODEL_DIR, valid_file

MODEL = "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
REVISION = "a06e946bb6b655725eafa393f4a9745d460374c9"
MODEL_URL = f"https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/{REVISION}/{MODEL}"
MODEL_SHA = "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597"
BUILD = "b13584"
ARCHIVE = f"llama-{BUILD}-bin-win-vulkan-x64.zip"
BUILD_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/{ARCHIVE}"
BUILD_SHA = "7d4e626f47b5e200819ab21745386cd745dbcf0e8fc5015418ee30740eb5cf0f"


def server_path(directory: Path) -> Path | None:
    custom = os.getenv("SIGNAL_LLAMA_SERVER")
    if custom:
        path = Path(custom).resolve()
    elif os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64"):
        path = directory / BUILD / "llama-server.exe"
    else:
        binary = shutil.which("llama-server")
        if not binary:
            return None
        path = Path(binary)
    return path if path.is_file() else None


def download(path: Path, url: str, digest: str):
    if valid_file(path, digest):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    for attempt in range(4):
        offset = partial.stat().st_size if partial.exists() else 0
        print(f"Downloading {path.name} from {offset // 1_000_000} MB", flush=True)
        try:
            headers = {"Range": f"bytes={offset}-"} if offset else {}
            with httpx.stream("GET", url, headers=headers, timeout=90, follow_redirects=True) as response:
                if response.status_code == 416 and offset:
                    partial.unlink()
                    continue
                response.raise_for_status()
                append = response.status_code == 206
                if append and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                    raise ValueError("Invalid byte range")
                with partial.open("ab" if append else "wb") as target:
                    for block in response.iter_bytes(1024 * 1024):
                        target.write(block)
            break
        except httpx.HTTPError as error:
            if attempt == 3:
                raise RuntimeError(f"Download failed for {path.name}: {type(error).__name__}") from None
            time.sleep(2 ** attempt)
    if not valid_file(partial, digest):
        partial.unlink(missing_ok=True)
        raise ValueError(f"Invalid SHA-256 for {path.name}")
    partial.replace(path)


def install(directory: Path = MODEL_DIR):
    if os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64") and not os.getenv("SIGNAL_LLAMA_SERVER"):
        archive = directory / ARCHIVE
        download(archive, BUILD_URL, BUILD_SHA)
        destination = directory / BUILD
        destination.mkdir(exist_ok=True)
        with ZipFile(archive) as package:
            for entry in package.infolist():
                name = Path(entry.filename).name
                if name.endswith(".dll") or name == "llama-server.exe" or name.startswith("LICENSE"):
                    contents = package.read(entry)
                    path = destination / name
                    if valid_file(path, hashlib.sha256(contents).hexdigest()):
                        continue
                    with NamedTemporaryFile(dir=destination, delete=False) as target:
                        target.write(contents)
                    Path(target.name).replace(path)
    if not server_path(directory):
        raise SystemExit("Install llama-server from llama.cpp or set SIGNAL_LLAMA_SERVER to its path.")
    download(directory / MODEL, MODEL_URL, MODEL_SHA)
    print("Qwen3 4B verified. Run npm start.")


if __name__ == "__main__":
    install()
