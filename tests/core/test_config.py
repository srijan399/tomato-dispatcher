import pytest
from pydantic import ValidationError

from backend.core.config import Settings


def test_settings_require_password(monkeypatch):
    monkeypatch.delenv("TOMATO_DB_PASSWORD", raising=False)
    with pytest.raises(ValidationError, match="db_password"):
        Settings(_env_file=None)


def test_settings_hide_password(monkeypatch):
    monkeypatch.setenv("TOMATO_DB_PASSWORD", "local-test-secret")
    monkeypatch.setenv("TOMATO_DB_PORT", "55500")
    settings = Settings(_env_file=None)
    assert settings.db_port == 55500
    assert "local-test-secret" not in repr(settings)


@pytest.mark.parametrize("port", [0, 65536, "invalid"])
def test_invalid_port(port):
    with pytest.raises(ValidationError, match="db_port"):
        Settings(_env_file=None, db_password="placeholder", db_port=port)


def test_empty_password():
    with pytest.raises(ValidationError, match="db_password"):
        Settings(_env_file=None, db_password="")


def test_grading_requires_timezone():
    with pytest.raises(ValidationError, match="eval_until"):
        Settings(
            _env_file=None, db_password="fixture", eval_until="2027-01-03T17:22:00"
        )
