"""Where Project Athena keeps its data and which port it listens on.

Read from the environment once at import, with `reload()` for tests. Every
variable starts with `PROJECT_ATHENA_`; the names from before the rename,
`ATHENA_LITE_`, are still read when the new one is not set:

    PROJECT_ATHENA_DATA_DIR   the data folder (database, app key, logs)
    PROJECT_ATHENA_PORT       the port, 7300 by default
    PROJECT_ATHENA_DOCKER     0 never uses Docker

The data folder had the old name before 0.5.0. The first start after the
update moves it to the new name (`move_old_data`).

Project Athena only ever listens on this computer (127.0.0.1). There is no
setting for another address: the app has no login, so it must not be
reachable from the network.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

VERSION = "0.9.6"
#: The oldest phone app (mobile/) this computer works with; the app holds the oldest computer it works with.
MIN_APP = "0.9.0"
APP_NAME = "Project Athena"
HOST = "127.0.0.1"
DEFAULT_PORT = 7300


OLD_APP_NAME = "Athena Lite"


def env(name: str, default: str = "") -> str:
    """`PROJECT_ATHENA_<name>`, else the old `ATHENA_LITE_<name>`, else default."""
    for prefix in ("PROJECT_ATHENA_", "ATHENA_LITE_"):
        value = os.environ.get(prefix + name)
        if value is not None and value.strip():
            return value.strip()
    return default


def _data_dir_named(app: str, linux: str) -> Path:
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / app
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / app
    base = os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(base) / linux


def default_data_dir() -> Path:
    """The per-user data folder for this operating system."""
    return _data_dir_named(APP_NAME, "project-athena")


def old_data_dir() -> Path:
    """Where the data folder was before the rename."""
    return _data_dir_named(OLD_APP_NAME, "athena-lite")


def move_old_data(new: Path, old: Path) -> bool:
    """Move the data folder from its old name to the new one, once.

    Only when the old folder has a database and the new one has none. The
    desktop app may already have made the new folder for its own log, so
    what is in the old folder moves in beside it, never over a file. The old
    folder is removed when it is empty. True when anything moved.
    """
    db = "athena-lite.db"
    if not (old / db).is_file() or (new / db).exists():
        return False
    if not new.exists():
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
        return True
    for item in old.iterdir():
        target = new / item.name
        if not target.exists():
            item.rename(target)
        elif item.is_dir() and target.is_dir():
            move_old_data_tree(item, target)
    try:
        old.rmdir()
    except OSError:
        pass
    return True


def move_old_data_tree(old: Path, new: Path) -> None:
    """Move what is in old into new, keeping what new already has."""
    for item in old.iterdir():
        target = new / item.name
        if not target.exists():
            item.rename(target)
        elif item.is_dir() and target.is_dir():
            move_old_data_tree(item, target)
    try:
        old.rmdir()
    except OSError:
        pass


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
    raw_dir = env("DATA_DIR")
    data_dir = Path(raw_dir).expanduser() if raw_dir else default_data_dir()
    try:
        port = int(env("PORT") or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    return Settings(data_dir=data_dir, port=port)


settings = _load()


def reload() -> Settings:
    """Read the environment again. Tests call this after changing it."""
    global settings
    settings = _load()
    return settings
