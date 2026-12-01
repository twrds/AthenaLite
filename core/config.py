"""Where Athena Lite keeps its data and which port it listens on.

Read from the environment once at import, with `reload()` for tests. Every
variable starts with `ATHENA_LITE_`:

    ATHENA_LITE_DATA_DIR   the data folder (database, app key, logs)
    ATHENA_LITE_PORT       the port, 7300 by default

Athena Lite only ever listens on this computer (127.0.0.1). There is no
setting for another address: the app has no login, so it must not be
reachable from the network.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

VERSION = "0.3.10"
APP_NAME = "Athena Lite"
HOST = "127.0.0.1"
DEFAULT_PORT = 7300


def default_data_dir() -> Path:
    """The per-user data folder for this operating system."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(base) / "athena-lite"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    port: int
    host: str = HOST
    version: str = VERSION

    @property
    def db_path(self) -> Path:
        return self.data_dir / "athena-lite.db"

    @property
    def app_key_path(self) -> Path:
        return self.data_dir / ".app_key"


def _load() -> Settings:
    raw_dir = os.environ.get("ATHENA_LITE_DATA_DIR", "").strip()
    data_dir = Path(raw_dir).expanduser() if raw_dir else default_data_dir()
    try:
        port = int(os.environ.get("ATHENA_LITE_PORT", "") or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    return Settings(data_dir=data_dir, port=port)


settings = _load()


def reload() -> Settings:
    """Read the environment again. Tests call this after changing it."""
    global settings
    settings = _load()
    return settings
