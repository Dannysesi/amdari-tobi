from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from app.config import get_settings
from app.routes import crm, dashboard, events, retell
from app.security import redact_phones_in_text


class _PhoneRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_phones_in_text(record.msg)
        return True


def _configure_logging() -> None:
    root = logging.getLogger()
    redactor = _PhoneRedactionFilter()
    for handler in root.handlers:
        handler.addFilter(redactor)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.addFilter(redactor)
        root.addHandler(handler)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _configure_logging()
    settings = get_settings()
    settings.validate_for_mode()
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="Amdari AI Call System",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.get("/healthz", response_class=PlainTextResponse, include_in_schema=False)
    def healthz() -> str:
        return "ok"

    app.include_router(events.router)
    app.include_router(crm.router)
    app.include_router(retell.router)
    app.include_router(dashboard.router)
    return app


app = create_app()
