from __future__ import annotations

import json
import os
import time
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://localhost:5432/amdari_calls_test")
os.environ.setdefault("CALL_MODE", "simulate")
os.environ["CRM_URL"] = ""
os.environ.setdefault("CRM_INBOUND_SECRET", "test-crm-inbound-secret")
os.environ.setdefault("CRM_OUTBOUND_SECRET", "test-crm-outbound-secret")
os.environ.setdefault("PAYMENTS_SIGNING_SECRET", "test-payments-secret")
os.environ.setdefault("INTERNAL_API_KEY", "test-internal-key")
os.environ.setdefault("RETELL_API_KEY", "test-retell-key")

from app.config import get_settings  # noqa: E402
from app.db import get_engine, get_session_factory, reset_engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.security import compute_signature  # noqa: E402
from app.services.eligibility import get_or_create_settings  # noqa: E402


def signed_headers(secret: str, raw_body: bytes, *, ts: int | None = None) -> dict[str, str]:
    stamp = str(int(time.time()) if ts is None else ts)
    sig = compute_signature(secret, stamp, raw_body)
    return {
        "X-Timestamp": stamp,
        "X-Signature": sig,
        "Content-Type": "application/json",
    }


def json_bytes(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


@pytest.fixture(autouse=True)
def clean_db() -> Generator[None, None, None]:
    get_settings.cache_clear()
    reset_engine()
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE calls, payments, leads, events, suppressions, settings "
                "RESTART IDENTITY CASCADE"
            )
        )
    with get_session_factory()() as db:
        get_or_create_settings(db)
        db.commit()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client() -> Generator[TestClient, None, None]:
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
