"""Encryption for the credentials Project Athena keeps in its database.

Each secret is sealed with Fernet before it reaches the column, and the key
that opens it lives outside the database, in `<data>/.app_key`. A copied
database file, a synced folder or a backup holds only ciphertext.

Ciphertext carries the marker `PREFIX` and is stored as text. Sealing is safe
to repeat (an already sealed value is returned as is), and whether a value is
sealed can be read from the value itself.

The protection is at rest only. The running app can read `.app_key`, and so
can anything else with the same file access. That is the trade for an app that
starts without a passphrase.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from cryptography import fernet

from core import config

logger = logging.getLogger("athena.secrets")

PREFIX = "enc:"
_TAIL = 4
_MASK = "•" * _TAIL


def _provision_key(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    material = fernet.Fernet.generate_key()
    path.write_bytes(material)
    try:
        path.chmod(0o600)
    except OSError:
        # No POSIX mode bits (Windows, some mounts). The per-user data folder
        # carries the restriction there.
        pass
    return material


@lru_cache(maxsize=1)
def _cipher() -> fernet.Fernet:
    """Built on first use, so importing this module never creates a key file."""
    path = config.settings.app_key_path
    material = path.read_bytes() if path.exists() else _provision_key(path)
    return fernet.Fernet(material)


def reset_for_tests() -> None:
    _cipher.cache_clear()


def encrypt(plaintext: str) -> str:
    if not plaintext:
        return ""
    if plaintext.startswith(PREFIX):
        return plaintext
    return PREFIX + _cipher().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(value: str) -> str:
    """The plain text behind a stored value. A value the key cannot open
    reads as empty (a database restored without its key), which the page
    shows as "no key saved"."""
    if not value:
        return ""
    if not value.startswith(PREFIX):
        return value
    try:
        return _cipher().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except fernet.InvalidToken:
        logger.error("A stored secret does not match the app key. Enter it again.")
    except Exception as exc:  # noqa: BLE001
        logger.error("Could not open a stored secret: %s", exc.__class__.__name__)
    return ""


def is_encrypted(value: str) -> bool:
    return bool(value) and value.startswith(PREFIX)


def hint(plaintext: str) -> str:
    """Four characters to tell two keys apart: the tail, or a mask when the
    key is too short to spare one."""
    trimmed = (plaintext or "").strip()
    return trimmed[-_TAIL:] if len(trimmed) >= 8 else _MASK
