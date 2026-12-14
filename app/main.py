from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db import create_db_engine, create_session_factory, init_db
from app.provider import GroqProviderClient
from app.routes.admin import router as admin_router
from app.routes.chat import router as chat_router
from app.routes.usage import router as usage_router


def create_app(
    settings: Settings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_db_engine(cfg.normalized_database_url)
        init_db(engine)
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient()
        app.state.settings = cfg
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.provider = GroqProviderClient(cfg, client)
        try:
            yield
        finally:
            if owns_client:
                await client.aclose()
            engine.dispose()

    app = FastAPI(title="Minimal LLM Gateway", version="1.0.0", lifespan=lifespan)

    @app.exception_handler(HTTPException)
    async def clean_http_exception_handler(_request: Request, exc: HTTPException):
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": "http_error", "message": str(exc.detail)}},
        )

    @app.get("/health", tags=["health"])
    def health(request: Request):
        with request.app.state.session_factory() as session:
            session.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}

    app.include_router(chat_router)
    app.include_router(usage_router)
    app.include_router(admin_router)
    return app


app = create_app()
