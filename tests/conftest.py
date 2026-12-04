"""Test setup.

Every test runs against its own data folder and its own home folder, so no
test can read or write the real app data, a real vault or a real Obsidian
config. The environment is set before any app module is imported.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_SESSION = Path(tempfile.mkdtemp(prefix="project-athena-tests-"))
# The tests set the old names, which are read when a new one is not set
# (core/config.py env): a new one in this shell would win over them.
for _name in [n for n in os.environ if n.startswith("PROJECT_ATHENA_")]:
    del os.environ[_name]
os.environ["ATHENA_LITE_DATA_DIR"] = str(_SESSION / "data")
os.environ["ATHENA_LITE_OBSIDIAN_CONFIG"] = str(_SESSION / "obsidian.json")
os.environ["HOME"] = str(_SESSION / "home")
# Tests start the mail worker themselves where they need it.
os.environ["ATHENA_LITE_MAIL_WORKER"] = "0"
# The calendar worker too: tests refresh calendars by hand.
os.environ["ATHENA_LITE_CALENDAR_WORKER"] = "0"
# Schedules run only when a test calls them (src/scheduler.py tick and events).
os.environ["ATHENA_LITE_SCHEDULER"] = "0"
# Chats are named by the model only in the tests that say so.
os.environ["ATHENA_LITE_TITLES"] = "0"
# No test asks GitHub for updates unless it says so.
os.environ["ATHENA_LITE_UPDATE_CHECK"] = "0"
# This computer's own Docker is never used (src/dockerbox.py); tests use tests/fake_docker.py.
os.environ["ATHENA_LITE_DOCKER"] = "0"
os.environ["USERPROFILE"] = str(_SESSION / "home")
(_SESSION / "home").mkdir(parents=True, exist_ok=True)

BASE_URL = "http://127.0.0.1:7300"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A fresh data folder, home folder and Obsidian config for one test."""
    from core import config, database, netlog, secret_storage
    from src import contextfit, live, phoneapp, tokencount

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("ATHENA_LITE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ATHENA_LITE_OBSIDIAN_CONFIG", str(tmp_path / "obsidian.json"))
    monkeypatch.setenv("ATHENA_LITE_PORT", "7300")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    netlog.flush()
    database.dispose()
    config.reload()
    secret_storage.reset_for_tests()
    live.reset()
    tokencount.reset()
    contextfit.reset()
    phoneapp.reset()
    netlog.configure("public")
    database.init_db()
    if "src.outlookbridge" in sys.modules:
        sys.modules["src.outlookbridge"].DATE_FORM.update(checked=False, form=None)
    yield {"home": home, "data": tmp_path / "data", "obsidian": tmp_path / "obsidian.json"}
    netlog.flush()
    try:
        from src import vaultservice

        with vaultservice._lock:
            vaultservice._stop_locked()
    except ImportError:
        pass
    database.dispose()


@pytest.fixture
def db(env):
    from core.database import SessionLocal

    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def client(env):
    from fastapi.testclient import TestClient

    import app

    with TestClient(app.create_app(), base_url=BASE_URL) as test_client:
        yield test_client
