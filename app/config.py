from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    database_url: str = "postgresql+asyncpg://app:app@localhost:5433/calls"
    # A final call is `settled` once no event has reached us for this many seconds.
    settle_window_seconds: int = Field(default=120, ge=0)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


def app_settings(request: Request) -> Settings:
    """The settings this app was built with. create_app stores them on app.state."""
    # app.state is untyped; this annotation keeps mypy --strict happy.
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(app_settings)]
