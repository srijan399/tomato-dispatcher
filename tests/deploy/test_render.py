import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def render(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    from deploy import render

    monkeypatch.setattr(
        render.os,
        "environ",
        {
            "DATABASE_URL": "postgresql://demo:pass%40word@internal:5432/orders",
        },
    )
    return render


def test_internal_url_and_migrations(render, monkeypatch):
    migrate = Mock()
    monkeypatch.setattr(subprocess, "run", migrate)
    render.prepare_database()
    migrate.assert_called_once_with(
        ["dbmate", "--wait", "--no-dump-schema", "migrate"], check=True
    )
    assert os.environ["TOMATO_DB_HOST"] == "internal"
    assert os.environ["TOMATO_DB_PORT"] == "5432"
    assert os.environ["TOMATO_DB_NAME"] == "orders"
    assert os.environ["TOMATO_DB_USER"] == "demo"
    assert os.environ["TOMATO_DB_PASSWORD"] == "pass@word"
    assert os.environ["TOMATO_DB_SSLMODE"] == "require"


def test_failed_migration_blocks_startup(render, monkeypatch):
    failed = Mock(side_effect=subprocess.CalledProcessError(1, ["dbmate"]))
    monkeypatch.setattr(subprocess, "run", failed)
    with pytest.raises(subprocess.CalledProcessError):
        render.prepare_database()
