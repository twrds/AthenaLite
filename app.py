"""Project Athena: start the local server and open the app.

    python app.py              start and open the browser
    python app.py --no-open    start without opening a browser
    python app.py --port 7301  use another port

The server only listens on 127.0.0.1. One copy runs per data folder: a second
start opens the first one instead. The desktop app starts it with
`ATHENA_LITE_DESKTOP=1` (see src/desktop.py).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from core import config, database, netlog
from core.exceptions import AthenaError
from core.middleware import SecurityMiddleware

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

log = logging.getLogger("athena")


class NoCacheStatic(StaticFiles):
    """Static files are read fresh on every reload: there is no build step,
    so a stale cached module would mean a page made of two versions."""

    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _startup() -> None:
    from src import livehooks, scheduler

    database.init_db()
    livehooks.install()
    scheduler.install()
    netlog.install()
    db = database.SessionLocal()
    try:
        netlog.configure(database.get_pref(db, "egressLog", "public"))
        from src import remote

        # Reaching this computer from other devices: the address check reads this.
        remote.load(database.get_pref(db, "remote"))
        netlog.prune(db)
        from src import agentrun, endpoints, workflowrun

        endpoints.migrate_single_key(db)
        # Runs that were working or waiting when the app closed.
        agentrun.recover(db)
        workflowrun.recover(db)
    finally:
        db.close()


def _refresh_remote() -> None:
    from src import remote

    checked = remote.status()
    if not checked["running"]:
        return
    saved = remote.snapshot()
    hosts = list(remote.hosts_for(checked["dnsName"]))
    if hosts and hosts != saved["hosts"]:
        db = database.SessionLocal()
        try:
            value = {**saved, "hosts": hosts, "url": remote.address(saved["kind"], checked["dnsName"])}
            database.set_pref(db, "remote", value)
            db.commit()
            remote.load(value)
        finally:
            db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
    from src import live, updates, vaultservice

    _startup()
    live.attach(asyncio.get_running_loop())
    await vaultservice.start(asyncio.get_running_loop())
    mail_worker = os.environ.get("ATHENA_LITE_MAIL_WORKER", "1") != "0"
    if mail_worker:
        from src import mailwork

        await mailwork.start_worker()
    from src import calendarwork

    await calendarwork.start_worker()
    from src import scheduler

    # Schedules: times that come, and missed ones from while the app was closed.
    await scheduler.start_worker()
    if config.env("DOCKER", "1") != "0":
        from src import dockerbox

        # Ask Docker once now, in the background, so the first chat already knows.
        dockerbox.seen_running()
    from src import remote

    if remote.is_on():
        # This computer's tailnet name may have changed while the app was closed.
        threading.Thread(target=_refresh_remote, name="remote-check", daemon=True).start()
    update_task = asyncio.create_task(updates.loop()) if os.environ.get("ATHENA_LITE_UPDATE_CHECK", "1") != "0" else None
    try:
        yield
    finally:
        if update_task is not None:
            update_task.cancel()
        if mail_worker:
            from src import mailwork

            await mailwork.stop_worker()
        from src import calendarwork

        await calendarwork.stop_worker()
        await scheduler.stop_worker()
        from src import connections, outlookbridge

        outlookbridge.shutdown()
        # Helper processes of command connections, and their proxies.
        await asyncio.to_thread(connections.shutdown)
        await vaultservice.stop()
        netlog.flush(timeout=2)
        live.attach(None)


def web_manifest() -> dict[str, Any]:
    return {
        "name": config.APP_NAME, "short_name": "Athena", "start_url": "/#/chat", "scope": "/", "display": "standalone",
        "background_color": "#FBFBFA", "theme_color": "#FBFBFA",
        "icons": [{"src": "/static/img/icon-180.png", "sizes": "180x180", "type": "image/png"},
                  {"src": "/static/img/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"}],
    }


def create_app() -> FastAPI:
    app = FastAPI(title=config.APP_NAME, version=config.VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(AthenaError)
    async def athena_error(_request: Request, exc: AthenaError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"error": exc.to_dict()})

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"error": {"kind": "bad-request", "message": "The request was not understood."}})

    from routes import api_router
    from routes.claude_routes import mcp_router

    app.include_router(api_router)
    # Claude Desktop's MCP endpoint: outside /api, behind its own key.
    app.include_router(mcp_router)
    app.mount("/static", NoCacheStatic(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> JSONResponse:
        """Add to Home Screen: opens full screen like an app (on HTTPS, so with Tailscale)."""
        return JSONResponse(web_manifest(), media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(STATIC / "img" / "icon-64.png")

    app.add_middleware(SecurityMiddleware, port=config.settings.port)
    return app


def _open_when_ready(url: str, port: int) -> None:
    def wait() -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((config.HOST, port), timeout=0.5):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.2)

    threading.Thread(target=wait, daemon=True).start()


#: Seconds open requests get to finish when the server stops. The page's live
#: stream never finishes by itself, so without a limit the server would stop
#: listening but never exit: Ctrl+C would hang and an update would not restart.
SHUTDOWN_GRACE = 3


def server_config(port: int, *, own_log: bool = False) -> Any:
    """`own_log`: uvicorn's messages go to the app's log (desktop mode) instead of the terminal."""
    import uvicorn

    extra: dict[str, Any] = {"log_config": None} if own_log else {}
    return uvicorn.Config(create_app(), host=config.HOST, port=port, log_level="warning", reload=False,
                          timeout_graceful_shutdown=SHUTDOWN_GRACE, **extra)


def main() -> None:
    parser = argparse.ArgumentParser(description="Project Athena")
    parser.add_argument("--no-open", action="store_true", help="do not open a browser")
    parser.add_argument("--port", type=int, help=f"port (default {config.DEFAULT_PORT})")
    args = parser.parse_args()
    if args.port:
        os.environ["PROJECT_ATHENA_PORT"] = str(args.port)
        config.reload()

    import uvicorn

    from src import desktop

    on_desktop = desktop.enabled()
    if not config.env("DATA_DIR"):
        # The first start after the rename moves the data folder to its new name.
        config.move_old_data(config.default_data_dir(), config.old_data_dir())
    data_dir = config.settings.data_dir
    if on_desktop:
        desktop.log_to_file(data_dir)
    else:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    lock = desktop.claim(data_dir)
    if lock is None:
        # Another Project Athena has this data folder: use that one.
        other = desktop.running_port(data_dir) or config.settings.port
        if on_desktop:
            desktop.say(desktop.running_line(other))
        else:
            print(f"Project Athena is already running on http://{config.HOST}:{other}")
            if not args.no_open:
                webbrowser.open(f"http://{config.HOST}:{other}")
        return
    sockets = None
    if on_desktop:
        # The usual port when it is free, else any free one.
        sock = desktop.listen(config.settings.port)
        sockets = [sock]
        os.environ["PROJECT_ATHENA_PORT"] = str(sock.getsockname()[1])
        config.reload()
    port = config.settings.port
    url = f"http://{config.HOST}:{port}"
    # On the desktop, stdout carries only the ready line.
    say = log.info if on_desktop else print
    say(f"Project Athena {config.VERSION} on {url}")
    say(f"Data: {data_dir}")
    if not on_desktop and not args.no_open:
        _open_when_ready(url, port)
    from src import live, updates

    class Server(uvicorn.Server):
        """Ends the page's live stream first, so stopping (Ctrl+C, or a restart
        after an update) does not wait on it."""

        def handle_exit(self, sig: int, frame: Any) -> None:
            live.close_all()
            super().handle_exit(sig, frame)

        async def startup(self, sockets: Any = None) -> None:
            await super().startup(sockets=sockets)
            if not self.should_exit:
                lock.announce(port)
                if on_desktop:
                    from src import background

                    # Before the ready line, so the window knows whether to stay hidden at login.
                    db = database.SessionLocal()
                    try:
                        background.tell(bool(database.get_pref(db, "keepRunning", False)))
                    finally:
                        db.close()
                    desktop.say(desktop.ready_line(port))

    server = Server(server_config(port, own_log=on_desktop))

    def stop() -> None:
        live.close_all()
        server.should_exit = True

    updates.on_exit(stop)
    if on_desktop:
        # How an update the desktop app installs is going, and when the window
        # closed or the desktop app is gone.
        desktop.on_update_state(updates.desktop_state)
        desktop.watch_stdin(stop)
    try:
        server.run(sockets=sockets)
    finally:
        lock.release()
    # 75 or 76 after an update: the launcher starts the app again.
    sys.exit(updates.exit_code())


if __name__ == "__main__":
    main()
