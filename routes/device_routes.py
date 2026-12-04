"""Other devices: the session, signing in, the device list, remote access and running in the background.

What a device may reach is decided before these run (core/middleware.py): a
device that is not signed in reaches only `/api/session` and signing in, and
everything that changes this computer answers only on it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from core import config, netlog
from core.database import get_db, get_pref, set_pref
from core.exceptions import BadRequest, NotFound
from src import background, devices, live, phoneapp, remote

router = APIRouter(tags=["devices"])


def _header(request: Request, name: str) -> str:
    return str(request.headers.get(name) or "")


@router.get("/session")
def session(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Who is asking: this computer, a signed-in device, or a device that has to sign in."""
    device = devices.of(request)
    remote_request = devices.is_remote(request)
    return {"version": config.VERSION, "remote": remote_request, "signedIn": not remote_request or device is not None,
            "device": device, "host": remote.snapshot()["hosts"][:1], "computer": remote.computer_name(),
            "app": phoneapp.offer() if device is not None else None}


@router.get("/devices/app")
def phone_app() -> dict[str, Any]:
    """The newest phone app, and whether this computer already keeps its Android copy."""
    kept = phoneapp.cached()
    return {**(phoneapp.offer() or {"version": None, "android": False}),
            "size": kept["size"] if kept else None, "sha256": kept["sha256"] if kept else None}


@router.get("/devices/app.apk")
async def phone_app_apk() -> FileResponse:
    """The Android app of the latest release, for a signed-in phone to install (docs/PLAN-mobile.md, stage 7)."""
    kept = await phoneapp.apk()
    return FileResponse(kept["path"], media_type="application/vnd.android.package-archive", filename=kept["name"],
                        headers={"X-Athena-Sha256": kept["sha256"], "Cache-Control": "no-store"})


@router.post("/devices/signin")
def sign_in(request: Request, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> JSONResponse:
    if not devices.is_remote(request):
        raise BadRequest("This computer needs no code.")
    agent = _header(request, "user-agent")
    login = _header(request, "tailscale-user-login")
    try:
        device, key = devices.sign_in(db, str(payload.get("code") or ""), payload.get("name"), agent=agent, login=login)
    except devices.SignInError as exc:
        return JSONResponse(status_code=400 if exc.kind != "too-many" else 429,
                            content={"error": {"kind": exc.kind, "message": exc.message}})
    netlog.note_device(device.name, login)
    live.publish("devices", {"added": device.id})
    if payload.get("client") == "app":
        # The phone app keeps the key in the Keychain or Keystore and sends it as a Bearer key.
        return JSONResponse({"device": devices.as_dict(device, device.id), "key": key})
    response = JSONResponse({"device": devices.as_dict(device, device.id)})
    https = _header(request, "x-forwarded-proto").lower() == "https"
    response.set_cookie(devices.COOKIE, key, max_age=devices.COOKIE_SECONDS, httponly=True, samesite="strict",
                        secure=https, path="/")
    return response


@router.post("/devices/signout")
def sign_out(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """A device signs itself out: its key ends."""
    device = devices.of(request)
    if device is not None:
        devices.remove(db, device["id"])
        live.publish("devices", {"removed": device["id"]})
    response = JSONResponse({"ok": True})
    response.delete_cookie(devices.COOKIE, path="/")
    return response


@router.get("/devices")
def device_list(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    current = (devices.of(request) or {}).get("id", "")
    return {"devices": devices.listing(db, current), "code": None if devices.is_remote(request) else devices.code_state()}


@router.post("/devices/code")
def device_code() -> dict[str, Any]:
    """A six-digit code for two minutes, to sign in one new device. While remote access is on, also the
    link the phone app scans to connect and sign in at once."""
    code = devices.new_code()
    saved = remote.snapshot()
    if saved["on"] and saved["url"]:
        code["link"] = remote.connect_link(saved["url"], code["code"])
        code["qr"] = remote.qr_svg(code["link"])
    return code


@router.delete("/devices/code")
def cancel_device_code() -> dict[str, Any]:
    devices.cancel_code()
    return {"ok": True}


@router.patch("/devices/{device_id}")
def rename_device(device_id: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    row = devices.rename(db, device_id, payload.get("name"))
    if row is None:
        raise NotFound("That device is not signed in.")
    live.publish("devices", {"renamed": device_id})
    return devices.as_dict(row)


@router.delete("/devices/{device_id}")
def remove_device(device_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    if not devices.remove(db, device_id):
        raise NotFound("That device is not signed in.")
    live.publish("devices", {"removed": device_id})
    return {"ok": True}


# Remote access.


def _remote_view(db: Session, checked: dict[str, Any] | None) -> dict[str, Any]:
    saved = remote.snapshot()
    data: dict[str, Any] = {**saved, "background": background.status(db), "port": config.settings.port}
    if checked is not None:
        data["tailscale"] = checked
    url = saved["url"] if saved["on"] else (remote.address(saved["kind"], checked["dnsName"]) if checked and checked.get("dnsName") else "")
    data["address"] = url
    data["qr"] = remote.qr_svg(url) if saved["on"] and url else ""
    return data


@router.get("/remote")
async def remote_status(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    # A device sees the setting and the address, not this computer's Tailscale details.
    checked = None if devices.is_remote(request) else await asyncio.to_thread(remote.status)
    return _remote_view(db, checked)


def _save_remote(db: Session, value: dict[str, Any]) -> None:
    set_pref(db, "remote", value)
    db.commit()
    remote.load(value)
    live.publish("prefs", {"keys": ["remote"]})


@router.patch("/remote")
async def remote_pick(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Pick Tailscale or Headscale (while off)."""
    kind = payload.get("kind")
    if kind not in remote.KINDS:
        raise BadRequest("Pick Tailscale or Headscale.")
    saved = remote.snapshot()
    if saved["on"] and kind != saved["kind"]:
        raise BadRequest("Turn remote access off first.")
    _save_remote(db, {**saved, "kind": kind})
    return _remote_view(db, await asyncio.to_thread(remote.status))


@router.post("/remote/on")
async def remote_on(payload: dict[str, Any] = Body(default={}), db: Session = Depends(get_db)) -> dict[str, Any]:
    kind = payload.get("kind") or remote.snapshot()["kind"]
    if kind not in remote.KINDS:
        raise BadRequest("Pick Tailscale or Headscale.")
    checked = await asyncio.to_thread(remote.status)
    if not checked["installed"]:
        raise BadRequest("Install Tailscale on this computer first.")
    if not checked["running"]:
        raise BadRequest("Open Tailscale and sign in, then try again.")
    try:
        await asyncio.to_thread(remote.serve_on, kind)
    except remote.ServeError as exc:
        return JSONResponse(status_code=400, content={"error": {"kind": "tailscale", "message": exc.message, "link": exc.link}})
    url = remote.address(kind, checked["dnsName"])
    _save_remote(db, {"on": True, "kind": kind, "hosts": list(remote.hosts_for(checked["dnsName"])), "url": url})
    # A phone finds nothing once the window is closed, unless Project Athena keeps running.
    if not get_pref(db, "keepRunning", False):
        set_pref(db, "keepRunning", True)
        db.commit()
        background.tell(True)
    return _remote_view(db, await asyncio.to_thread(remote.status))


@router.post("/remote/off")
async def remote_off(db: Session = Depends(get_db)) -> dict[str, Any]:
    saved = remote.snapshot()
    await asyncio.to_thread(remote.serve_off, saved["kind"])
    _save_remote(db, {**saved, "on": False, "url": ""})
    return _remote_view(db, await asyncio.to_thread(remote.status))


# Running in the background (desktop app).


@router.get("/background")
def background_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    return background.status(db)


@router.patch("/background")
def background_change(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    if "keepRunning" in payload:
        keep = payload["keepRunning"]
        if not isinstance(keep, bool):
            raise BadRequest("Use true or false.")
        set_pref(db, "keepRunning", keep)
        db.commit()
        background.tell(keep)
    if "openAtLogin" in payload:
        on = payload["openAtLogin"]
        if not isinstance(on, bool):
            raise BadRequest("Use true or false.")
        if not background.available():
            raise BadRequest("Open at login works in the desktop app.")
        try:
            background.set_login(on)
        except OSError as exc:
            raise BadRequest(f"The login item could not be changed: {exc.strerror or exc}") from None
    live.publish("prefs", {"keys": ["keepRunning"]})
    return background.status(db)
