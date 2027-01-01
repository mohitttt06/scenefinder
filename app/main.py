"""FastAPI application entry point serving API routes and static frontend."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.search import router as search_router
from app.config import Settings, get_settings
from app.engine.request_budget import SlidingWindowRateLimiter
from app.engine.search_service import SearchService
from app.engine.search_service_v2 import SearchServiceV2

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the SceneFinder FastAPI application."""
    resolved_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = resolved_settings
        app.state.search_service = SearchService(resolved_settings)
        app.state.search_service_v2 = SearchServiceV2(resolved_settings)
        app.state.rate_limiter = SlidingWindowRateLimiter(
            resolved_settings.v2_rate_limit_per_minute
        )
        try:
            yield
        finally:
            await app.state.search_service.close()
            await app.state.search_service_v2.close()

    app = FastAPI(
        title="SceneFinder",
        description="Automated Scenepack Discovery Engine for YouTube and Instagram",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.include_router(search_router)

    if FRONTEND_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def serve_frontend() -> FileResponse:
            return FileResponse(str(FRONTEND_DIR / "index.html"))

    return app


app = create_app()
