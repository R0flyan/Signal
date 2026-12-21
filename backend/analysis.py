import asyncio
import logging
from pathlib import Path

from .llm import Qwen
from .ml import LocalModel, Prediction
from .model_files import FILES
from .storage import Storage


class Analysis:
    """One local worker per single-user server. SQLite is the durable backlog."""

    def __init__(self, storage: Storage, directory: Path):
        self.storage = storage
        self.directory = directory
        self.model: LocalModel | None = None
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.status = "unavailable"

    def start(self):
        if self.task and not self.task.done():
            return
        if not self.model and not all((self.directory / name).is_file() for name in FILES):
            self.status = "unavailable"
            return
        self.status = "running"
        self.task = asyncio.create_task(self._run())

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    async def _run(self):
        try:
            if self.model is None:
                self.model = await asyncio.to_thread(LocalModel, self.directory)
            while rows := self.storage.pending_analysis():
                results = await self.predict([row["text"] for row in rows])
                self.storage.save_analysis(rows, results)
            self.status = "ready"
        except Exception as error:
            self.status = "error"
            # External exceptions can contain fragments of a review.
            logging.getLogger(__name__).error("Local analysis failed (%s)", type(error).__name__)

    async def predict(self, texts: list[str]) -> list[Prediction]:
        async with self.lock:
            if self.model is None:
                raise RuntimeError("Model not ready")
            return await asyncio.to_thread(self.model.predict, texts)


class DeepAnalysis:
    """Explicit, pausable pass. Yield between reviews so manual checks can get a turn."""

    def __init__(self, storage: Storage, directory: Path):
        self.storage = storage
        self.model = Qwen(directory)
        self.task: asyncio.Task | None = None
        self.failed = False
        self.paused = False

    @property
    def status(self):
        if self.task and not self.task.done():
            return "running"
        if not self.model.installed:
            return "unavailable"
        return "error" if self.failed else "ready"

    def start(self):
        self.paused = False
        if self.status in ("running", "unavailable"):
            return
        self.failed = False
        self.task = asyncio.create_task(self._run())

    async def _run(self):
        try:
            while not self.paused and (rows := self.storage.pending_analysis("qwen")):
                result = await self.model.predict(rows[0]["text"])
                self.storage.save_analysis(rows, [result], "qwen")
                await asyncio.sleep(0)
        except Exception as error:
            self.failed = True
            logging.getLogger(__name__).error("Qwen analysis failed (%s)", type(error).__name__)

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.model.close()
