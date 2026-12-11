import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.executions import ws_router as executions_ws_router
from app.api.v1.router import api_router
from app.api.v1.terminal import ws_router as terminal_ws_router
from app.core.config import settings
from app.core.database import get_session_factory
from app.core.redis import close_redis
from app.services.metric_sampler import metric_sampler_loop
from app.services.scheduler_service import scheduler_loop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("aiops.main")


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting %s (%s)", settings.APP_NAME, settings.APP_VERSION)
    bg_tasks: list[asyncio.Task] = []
    session_factory = get_session_factory()
    if settings.ENABLE_METRIC_SAMPLER:
        bg_tasks.append(asyncio.create_task(metric_sampler_loop(session_factory)))
    if settings.ENABLE_SCHEDULER:
        bg_tasks.append(asyncio.create_task(scheduler_loop(session_factory)))
    yield
    for t in bg_tasks:
        t.cancel()
    if bg_tasks:
        await asyncio.gather(*bg_tasks, return_exceptions=True)
    await close_redis()
    logger.info("Shutdown complete.")


def create_app() -> FastAPI:
    application = FastAPI(
        title=f"{settings.APP_NAME} API",
        version=settings.APP_VERSION,
        docs_url="/api/docs" if settings.ENABLE_API_DOCS else None,
        redoc_url="/api/redoc" if settings.ENABLE_API_DOCS else None,
        openapi_url="/api/openapi.json" if settings.ENABLE_API_DOCS else None,
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Accept"],
    )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
        # Never leak raw internals or credentials in unhandled error responses
        logger.exception("Unhandled application error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "服务器内部错误，请联系管理员查看系统日志"},
        )

    application.include_router(api_router, prefix=settings.API_V1_PREFIX)
    application.include_router(executions_ws_router)
    application.include_router(terminal_ws_router)
    return application


app = create_app()
