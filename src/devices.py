"""Other devices: signing in with a code, the device key, the list.

A request that arrives through the tailnet (src/remote.py) must carry a device
key. A new device asks for the six-digit code that Settings, Devices on the
computer itself shows for two minutes. With the right code it gets a long-lived
key in a cookie (HttpOnly, SameSite=Strict, Secure on HTTPS). Only the key's
SHA-256 is kept, so the database alone signs nobody in. Remove ends a device's
key at once. The computer itself never needs a code.

Guessing: a code takes five wrong tries and is then void, and twenty wrong
tries in ten minutes stop every sign-in for those ten minutes.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import Device, SessionLocal, now_ms

COOKIE = "pa_device"
CODE_SECONDS = 120
CODE_TRIES = 5
WINDOW_SECONDS = 600
WINDOW_TRIES = 20
#: Cookie life: about 400 days, the most browsers keep.
COOKIE_SECONDS = 400 * 24 * 3600
#: Last seen is written at most this often per device.
SEEN_SECONDS = 60
NAME_LIMIT = 60

_lock = threading.Lock()
_code: dict[str, Any] = {"code": "", "expires": 0.0, "tries": 0}
_misses: list[float] = []
#: key hash -> {id, name}; None until read from the database.
_keys: dict[str, dict[str, str]] | None = None
_seen: dict[str, float] = {}


class SignInError(Exception):
    def __init__(self, message: str, kind: str = "bad-code") -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def reset() -> None:
    """Forget codes, tries and the key cache. Tests."""
    global _keys
    with _lock:
        _code.update(code="", expires=0.0, tries=0)
        _misses.clear()
        _keys = None
        _seen.clear()


def forget_keys() -> None:
    """Read the keys from the database again on the next request."""
    global _keys
    with _lock:
        _keys = None


# The code.


def new_code(now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    code = f"{secrets.randbelow(1_000_000):06d}"
    with _lock:
        _code.update(code=code, expires=now + CODE_SECONDS, tries=0)
    return {"code": code, "expiresAt": int((now + CODE_SECONDS) * 1000), "seconds": CODE_SECONDS}


def code_state(now: float | None = None) -> dict[str, Any] | None:
    now = time.time() if now is None else now
    with _lock:
        if not _code["code"] or now >= _code["expires"]:
            return None
        return {"code": _code["code"], "expiresAt": int(_code["expires"] * 1000)}


def cancel_code() -> None:
    with _lock:
        _code.update(code="", expires=0.0, tries=0)


def _check_code(given: str, now: float) -> None:
    given = "".join(ch for ch in str(given or "") if ch.isdigit())
    with _lock:
        _misses[:] = [t for t in _misses if now - t < WINDOW_SECONDS]
        if len(_misses) >= WINDOW_TRIES:
            raise SignInError("Too many wrong codes. Wait ten minutes, then ask for a new code.", "too-many")
        if not _code["code"] or now >= _code["expires"]:
            raise SignInError("There is no code waiting, or it ran out. Ask for a new one on the computer.", "no-code")
        if len(given) == 6 and hmac.compare_digest(given, _code["code"]):
            _code.update(code="", expires=0.0, tries=0)
            return
        _misses.append(now)
        _code["tries"] += 1
        if _code["tries"] >= CODE_TRIES:
            _code.update(code="", expires=0.0, tries=0)
            raise SignInError("That code is wrong, and it was tried too often. Ask for a new one on the computer.", "no-code")
        raise SignInError("That code is wrong. Check the code on the computer and try again.")


def clean_name(name: Any, agent: str = "") -> str:
    text = " ".join(str(name or "").split())[:NAME_LIMIT]
    return text or guess_name(agent)


def guess_name(agent: str) -> str:
    agent = agent or ""
    for needle, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Macintosh", "Mac"),
                         ("Windows", "Windows PC"), ("CrOS", "Chromebook"), ("Linux", "Linux computer")):
        if needle in agent:
            return name
    return "A device"


def sign_in(db: Session, code: str, name: Any, *, agent: str = "", login: str = "", now: float | None = None) -> tuple[Device, str]:
    """Check the code; on success a new device and its key (shown once, in the cookie)."""
    now = time.time() if now is None else now
    _check_code(code, now)
    key = secrets.token_urlsafe(32)
    device = Device(name=clean_name(name, agent), key_hash=hash_key(key), login=str(login or "")[:200],
                    agent=str(agent or "")[:300], created_at=now_ms(), last_seen=now_ms())
    db.add(device)
    db.commit()
    forget_keys()
    return device, key


# The key.


def _load() -> dict[str, dict[str, str]]:
    global _keys
    with _lock:
        if _keys is not None:
            return _keys
    db = SessionLocal()
    try:
        rows = db.execute(select(Device.id, Device.name, Device.key_hash)).all()
    finally:
        db.close()
    loaded = {row.key_hash: {"id": row.id, "name": row.name} for row in rows if row.key_hash}
    with _lock:
        _keys = loaded
    return loaded


def lookup(key: str | None) -> dict[str, str] | None:
    """The device a key belongs to, or None."""
    if not key or len(key) > 200:
        return None
    return _load().get(hash_key(key))


def anyone() -> bool:
    """True when at least one device is signed in."""
    return bool(_load())


def known(device_id: str) -> bool:
    """True while this device is still signed in."""
    return any(item["id"] == device_id for item in _load().values())


def touch(device_id: str, now: float | None = None) -> bool:
    """Note when a device was last seen, at most once a minute. True when it wrote."""
    now = time.time() if now is None else now
    with _lock:
        if now - _seen.get(device_id, 0.0) < SEEN_SECONDS:
            return False
        _seen[device_id] = now

    def write() -> None:
        db = SessionLocal()
        try:
            row = db.get(Device, device_id)
            if row is not None:
                row.last_seen = int(now * 1000)
                db.commit()
        except Exception:  # noqa: BLE001  last seen is never load-bearing
            db.rollback()
        finally:
            db.close()

    threading.Thread(target=write, name="device-seen", daemon=True).start()
    return True


# The list.


def as_dict(device: Device, current: str = "") -> dict[str, Any]:
    return {"id": device.id, "name": device.name, "login": device.login, "createdAt": device.created_at,
            "lastSeen": device.last_seen, "current": device.id == current}


def listing(db: Session, current: str = "") -> list[dict[str, Any]]:
    rows = db.scalars(select(Device).order_by(Device.last_seen.desc())).all()
    return [as_dict(row, current) for row in rows]


def remove(db: Session, device_id: str) -> bool:
    row = db.get(Device, device_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    forget_keys()
    return True


def rename(db: Session, device_id: str, name: Any) -> Device | None:
    row = db.get(Device, device_id)
    if row is None:
        return None
    row.name = clean_name(name, row.agent)
    db.commit()
    forget_keys()
    return row


# Requests.


def of(request: Any) -> dict[str, str] | None:
    """The signed-in device a request came from, None on this computer itself."""
    state = getattr(request, "scope", {}).get("state") or {}
    return state.get("device")


def is_remote(request: Any) -> bool:
    state = getattr(request, "scope", {}).get("state") or {}
    return bool(state.get("remote"))
