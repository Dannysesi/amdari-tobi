from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CallMode = Literal["simulate", "test", "live"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="",
        alias="DATABASE_URL",
    )
    call_mode: CallMode = Field(default="simulate", alias="CALL_MODE")
    test_numbers: str = Field(default="", alias="TEST_NUMBERS")

    crm_inbound_secret: str = Field(default="", alias="CRM_INBOUND_SECRET")
    crm_outbound_secret: str = Field(default="", alias="CRM_OUTBOUND_SECRET")
    crm_url: str = Field(default="", alias="CRM_URL")
    lead_max_age_hours: int = Field(default=24, alias="LEAD_MAX_AGE_HOURS", ge=1)
    internal_api_key: str = Field(default="", alias="INTERNAL_API_KEY")

    retell_api_key: str = Field(default="", alias="RETELL_API_KEY")
    retell_from_number: str = Field(default="", alias="RETELL_FROM_NUMBER")
    retell_admissions_agent_id: str = Field(default="", alias="RETELL_ADMISSIONS_AGENT_ID")
    retell_onboarding_agent_id: str = Field(default="", alias="RETELL_ONBOARDING_AGENT_ID")
    cloudtalk_forward_number: str = Field(default="", alias="CLOUDTALK_FORWARD_NUMBER")

    public_api_url: str = Field(default="", alias="PUBLIC_API_URL")
    alert_webhook_url: str = Field(default="", alias="ALERT_WEBHOOK_URL")
    retention_days: int = Field(default=50, alias="RETENTION_DAYS", ge=1)
    worker_poll_seconds: float = Field(default=3.0, alias="WORKER_POLL_SECONDS", gt=0)

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalize_database_url(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        url = value.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    @field_validator("call_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @property
    def crm_webhook_url(self) -> str:
        base = self.crm_url.strip().rstrip("/")
        return f"{base}/api/webhooks/ai-calls" if base else ""

    @property
    def crm_retry_dispatch_url(self) -> str:
        base = self.crm_url.strip().rstrip("/")
        return f"{base}/api/ai-calls/retry-dispatch" if base else ""

    @property
    def test_number_set(self) -> set[str]:
        if not self.test_numbers.strip():
            return set()
        return {item.strip() for item in self.test_numbers.split(",") if item.strip()}

    def validate_for_mode(self) -> None:
        missing: list[str] = []
        for attr, env_name in [
            ("database_url", "DATABASE_URL"),
            ("crm_inbound_secret", "CRM_INBOUND_SECRET"),
            ("internal_api_key", "INTERNAL_API_KEY"),
        ]:
            if not getattr(self, attr).strip():
                missing.append(env_name)

        if self.crm_url.strip() and not self.crm_outbound_secret.strip():
            missing.append("CRM_OUTBOUND_SECRET")

        if self.call_mode == "test":
            if not self.test_number_set:
                missing.append("TEST_NUMBERS")
            for attr, env_name in [
                ("retell_api_key", "RETELL_API_KEY"),
                ("retell_from_number", "RETELL_FROM_NUMBER"),
                ("retell_admissions_agent_id", "RETELL_ADMISSIONS_AGENT_ID"),
                ("retell_onboarding_agent_id", "RETELL_ONBOARDING_AGENT_ID"),
            ]:
                if not getattr(self, attr).strip():
                    missing.append(env_name)

        if self.call_mode == "live":
            for attr, env_name in [
                ("retell_api_key", "RETELL_API_KEY"),
                ("retell_from_number", "RETELL_FROM_NUMBER"),
                ("retell_admissions_agent_id", "RETELL_ADMISSIONS_AGENT_ID"),
                ("retell_onboarding_agent_id", "RETELL_ONBOARDING_AGENT_ID"),
                ("public_api_url", "PUBLIC_API_URL"),
            ]:
                if not getattr(self, attr).strip():
                    missing.append(env_name)

        if missing:
            joined = ", ".join(missing)
            raise ValueError(
                f"Missing required environment variables for CALL_MODE={self.call_mode}: {joined}"
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
