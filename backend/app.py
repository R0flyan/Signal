import logging
import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from .analysis import Analysis, DeepAnalysis
from .marketplaces import MARKETPLACES, Marketplace, MarketplaceError, load_reviews
from .ml import TOPICS, Engine, Sentiment
from .model_files import MODEL_DIR
from .storage import Storage, VERSIONS


ROOT = Path(__file__).resolve().parents[1]
PREVIEW_LIMIT = 20_000


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: Annotated[SecretStr, Field(min_length=1, max_length=4096)]
    client_id: Annotated[str, Field(pattern=r"^[0-9]{1,32}$")] | None = None

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        key = value.get_secret_value().strip()
        if not key or any(not 33 <= ord(char) <= 126 for char in key):
            raise ValueError("Invalid key")
        return SecretStr(key)


class Preview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: Annotated[str, Field(min_length=1, max_length=PREVIEW_LIMIT)]
    engine: Engine = "rubert"


def create_app(data_dir: Path | None = None, *, transport: httpx.AsyncBaseTransport | None = None,
               model_dir: Path = MODEL_DIR) -> FastAPI:
    storage = Storage(data_dir or Path(os.getenv("SIGNAL_DATA_DIR", ROOT / ".signal-data")))
    analysis = Analysis(storage, model_dir)
    deep = DeepAnalysis(storage, model_dir)
    busy: set[Marketplace] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with httpx.AsyncClient(timeout=10, trust_env=False, transport=transport) as client:
            app.state.marketplace_client = client
            analysis.start()
            try:
                yield
            finally:
                await analysis.close()
                await deep.close()

    app = FastAPI(title="Сигнал", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    api = APIRouter(prefix="/api/v1")

    @app.middleware("http")
    async def protect_api(request: Request, call_next):
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        origin = request.headers.get("origin")
        allowed_origin = f"{request.url.scheme}://{request.url.netloc}"
        if (origin and origin != allowed_origin) or (
            request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-signal-request") != "1"
        ):
            return JSONResponse({"detail": "Запрос к API отклонён."}, 403, headers=headers)
        response = await call_next(request)
        response.headers.update(headers)
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, _error: RequestValidationError):
        message = "Проверьте формат Client-Id и API-ключа." if request.method == "PUT" else "Проверьте параметры запроса."
        if request.url.path == "/api/v1/analysis/preview":
            message = f"Введите текст отзыва длиной от 1 до {PREVIEW_LIMIT} символов."
        return JSONResponse({"detail": message}, status_code=422)

    @app.exception_handler(MarketplaceError)
    async def marketplace_error(_request: Request, error: MarketplaceError):
        headers = {"Retry-After": error.retry_after} if error.retry_after else None
        return JSONResponse({"detail": str(error), "code": error.code}, status_code=error.status, headers=headers)

    @contextmanager
    def exclusive(marketplace: Marketplace):
        if marketplace in busy:
            raise HTTPException(409, "Операция с площадкой уже выполняется.")
        busy.add(marketplace)
        try:
            yield
        finally:
            busy.remove(marketplace)

    @api.get("/connections")
    async def connections():
        connected = {row["marketplace"]: row for row in storage.list_connections()}
        return {"items": [
            {"marketplace": marketplace, "connected": marketplace in connected,
             "busy": marketplace in busy, "review_count": 0, "last_synced_at": None,
             "partial": False, "sync_error": None, **connected.get(marketplace, {})}
            for marketplace in MARKETPLACES
        ]}

    @api.put("/connections/{marketplace}")
    async def connect(marketplace: Marketplace, body: Credentials):
        if (marketplace == "ozon") != (body.client_id is not None):
            raise HTTPException(422, "Client-Id обязателен для Ozon и используется только для этой площадки.")
        with exclusive(marketplace):
            if storage.credentials(marketplace) is not None:
                raise HTTPException(409, "Кабинет уже подключён. Перед подключением другого кабинета отключите текущий.")
            credentials = (body.api_key.get_secret_value(), body.client_id)
            reviews, partial = await load_reviews(app.state.marketplace_client, marketplace, *credentials)
            storage.save_import(marketplace, reviews, partial, credentials)
            analysis.start()
        return await connections()

    @api.post("/connections/{marketplace}/sync")
    async def sync(marketplace: Marketplace):
        with exclusive(marketplace):
            credentials = storage.credentials(marketplace)
            if credentials is None:
                raise HTTPException(404, "Сначала подключите кабинет продавца.")
            try:
                reviews, partial = await load_reviews(app.state.marketplace_client, marketplace, *credentials)
            except MarketplaceError as error:
                storage.sync_failed(marketplace, str(error))
                raise
            storage.save_import(marketplace, reviews, partial)
            analysis.start()
        return await connections()

    @api.delete("/connections/{marketplace}", status_code=204)
    async def disconnect(marketplace: Marketplace):
        with exclusive(marketplace):
            storage.disconnect(marketplace)
        return Response(status_code=204)

    @api.get("/analysis")
    async def summary(marketplace: Marketplace | None = None, engine: Engine = "rubert"):
        worker = deep if engine == "qwen" else analysis
        return {**storage.analysis_summary(marketplace, engine),
                "status": worker.status, "version": VERSIONS[engine], "engine": engine,
                "model_loaded": analysis.model is not None if engine == "rubert" else deep.model.process is not None,
                "rubert_ready": analysis.model is not None, "qwen_installed": deep.model.installed,
                "topic_names": TOPICS, "preview_limit": PREVIEW_LIMIT}

    @api.post("/analysis/run", status_code=202)
    async def start_analysis(engine: Engine = "rubert"):
        worker = deep if engine == "qwen" else analysis
        worker.start()
        if worker.status == "unavailable":
            command = "setup:llm" if engine == "qwen" else "setup:ml"
            raise HTTPException(503, f"Модели не установлены. Выполните npm run {command}.")
        return {"status": worker.status}

    @api.post("/analysis/qwen/pause", status_code=202)
    async def pause_qwen():
        deep.paused = True
        return {"status": deep.status}

    @api.post("/analysis/preview")
    async def preview(body: Preview):
        if body.engine == "qwen":
            if not deep.model.installed:
                raise HTTPException(503, "Qwen не установлена. Выполните npm run setup:llm.")
            try:
                return (await deep.model.predict(body.text)).as_dict()
            except Exception as error:
                logging.getLogger(__name__).error("Qwen preview failed (%s)", type(error).__name__)
                raise HTTPException(503, "Qwen не завершила анализ. Повторите попытку или выберите RuBERT.") from None
        if analysis.model is None:
            raise HTTPException(503, "Модель ещё не готова. Проверьте состояние анализа.")
        try:
            return (await analysis.predict([body.text]))[0].as_dict()
        except Exception:
            raise HTTPException(503, "Не удалось выполнить локальный анализ.") from None

    @api.get("/reviews")
    async def reviews(marketplace: Marketplace | None = None,
                      q: Annotated[str, Query(max_length=200)] = "",
                      rating: Annotated[int | None, Query(ge=1, le=5)] = None,
                      sentiment: Sentiment | None = None, topic: str | None = None, engine: Engine = "rubert",
                      limit: Annotated[int, Query(ge=1, le=100)] = 12,
                      offset: Annotated[int, Query(ge=0, le=100_000_000)] = 0):
        if topic is not None and topic not in TOPICS:
            raise HTTPException(422, "Неизвестная тема.")
        return storage.list_reviews(marketplace, q.strip(), rating, limit, offset, sentiment, topic, engine)

    app.include_router(api)
    if (ROOT / "dist").is_dir():
        app.mount("/", StaticFiles(directory=ROOT / "dist", html=True), name="frontend")
    return app
