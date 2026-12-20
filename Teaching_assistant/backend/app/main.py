"""课程助教 FastAPI 入口。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.api.v1.alignment import router as alignment_router
from app.api.v1.ingest import router as ingest_router
from app.api.v1.reconstruction import router as reconstruction_router
from app.api.v1.routes import router
from app.api.v1.teaching import router as teaching_router
from app.core.config import Settings, get_settings
from app.core.database import build_engine, init_db
from app.core.logging import configure_logging
from app.providers import get_providers

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_PREVIEW = _STATIC_DIR / "static_classroom_preview.html"


def create_app(settings: Settings | None = None) -> FastAPI:
    """创建拥有独立数据库生命周期的应用实例。"""
    config = settings if settings is not None else get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging(config.log_level)
        application.state.providers = get_providers(config)
        application.state.provider_types = application.state.providers.resolved_types
        engine = build_engine(config)
        try:
            await init_db(engine)
            application.state.engine = engine
            application.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
            yield
        finally:
            await engine.dispose()
            await application.state.providers.close()

    application = FastAPI(title="AI 交互式课程助教", version="0.1.0", lifespan=lifespan)

    @application.exception_handler(StaleDataError)
    async def stale_session(_request: Request, _error: StaleDataError) -> JSONResponse:
        """并发更新冲突时提示客户端重新读取。"""
        return JSONResponse(status_code=409, content={"detail": "记录已更新，请重新读取后重试"})

    @application.get("/preview", include_in_schema=False)
    def static_classroom_preview() -> FileResponse:
        """提供 PPT + 电子黑板整屏静态教学预演页。"""
        return FileResponse(
            _STATIC_PREVIEW,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @application.middleware("http")
    async def no_cache_preview_assets(request: Request, call_next):
        """避免本地迭代时浏览器复用旧版预览静态资源。"""
        response = await call_next(request)
        if request.url.path == "/preview" or request.url.path.startswith("/preview-assets/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    application.mount(
        "/preview-assets",
        StaticFiles(directory=str(_STATIC_DIR)),
        name="preview-assets",
    )

    application.state.settings = config
    application.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH"],
        allow_headers=["Content-Type", "Authorization"],
    )
    application.include_router(router)
    application.include_router(ingest_router)
    application.include_router(alignment_router)
    application.include_router(reconstruction_router)
    application.include_router(teaching_router)
    return application


app = create_app()
