"""Fixtures shared by the mail tests: the fake mail server, an app client with
the mail worker kept off, and an account on the fake server."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.fake_mail_server import TEST_ADDRESS, TEST_PASSWORD, FakeMailServer


@pytest.fixture
def mail_server():
    with FakeMailServer() as server:
        yield server


def imap_account(server: FakeMailServer, **extra: Any) -> SimpleNamespace:
    """An account-shaped object for calling src/mail.py directly."""
    values = {"host": "127.0.0.1", "port": server.imap_port, "use_tls": False, "username": TEST_ADDRESS,
              "address": TEST_ADDRESS, "password": TEST_PASSWORD, "smtp_host": "127.0.0.1", "smtp_port": server.smtp_port,
              "smtp_use_tls": False, "smtp_username": None, "smtp_password": None, "name": "Sara Nordvik"}
    values.update(extra)
    return SimpleNamespace(**values)


def account_payload(server: FakeMailServer, **extra: Any) -> dict[str, Any]:
    payload = {"name": "Sara Nordvik", "address": TEST_ADDRESS, "host": "127.0.0.1", "port": server.imap_port,
               "useTls": False, "password": TEST_PASSWORD, "smtpHost": "127.0.0.1", "smtpPort": server.smtp_port,
               "smtpUseTls": False}
    payload.update(extra)
    return payload


@pytest.fixture
def mail_app(env, monkeypatch):
    """The app's test client, with the background mail worker off so syncs
    happen only when a test asks. Mounts the mail routes if the app does not
    yet."""
    from fastapi.testclient import TestClient

    import app
    from routes import mail_routes

    monkeypatch.setenv("ATHENA_LITE_MAIL_WORKER", "0")
    application = app.create_app()
    if not any(getattr(route, "path", "").startswith("/api/mail/") for route in application.routes):
        application.include_router(mail_routes.router, prefix="/api")
    with TestClient(application, base_url="http://127.0.0.1:7300") as test_client:
        yield test_client


@pytest.fixture
def account(mail_app, mail_server) -> dict[str, Any]:
    response = mail_app.post("/api/mail/accounts", json=account_payload(mail_server))
    assert response.status_code == 200, response.text
    return response.json()["account"]


@pytest.fixture
def synced(mail_app, account) -> dict[str, Any]:
    response = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    assert response.status_code == 200, response.text
    return response.json()
