import pytest
from pydantic import ValidationError

from app.config import Settings


def test_settle_window_defaults_to_120(monkeypatch: pytest.MonkeyPatch) -> None:
    """settle_window_seconds defaults to 120 when unset."""
    monkeypatch.delenv("SETTLE_WINDOW_SECONDS", raising=False)
    settings = Settings(_env_file=None)
    assert settings.settle_window_seconds == 120


def test_settle_window_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """SETTLE_WINDOW_SECONDS overrides the default."""
    monkeypatch.setenv("SETTLE_WINDOW_SECONDS", "5")
    settings = Settings(_env_file=None)
    assert settings.settle_window_seconds == 5


def test_negative_settle_window_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative settle_window_seconds fails validation."""
    monkeypatch.setenv("SETTLE_WINDOW_SECONDS", "-1")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
