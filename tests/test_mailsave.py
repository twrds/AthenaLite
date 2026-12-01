"""Mail attachments saved into the Vault (src/mailsave.py): the automatic rule
as new mail arrives, its settings, and the checks shared with the chat tool."""

from __future__ import annotations

from email.message import EmailMessage

import pytest

from core.database import SessionLocal, set_pref
from core.exceptions import BadRequest
from src import mailsave
from tests.mailfixtures import account, mail_app, mail_server, synced  # noqa: F401  pytest fixtures

pytestmark = pytest.mark.usefixtures("mail_server")


def _set(**values) -> None:
    db = SessionLocal()
    try:
        for key, value in values.items():
            set_pref(db, key, value)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def vault(env):
    folder = env["home"] / "Vault"
    (folder / ".obsidian").mkdir(parents=True)
    _set(vaultPath=str(folder))
    return folder


def _mail(sender: str, subject: str, files: list[tuple[str, bytes]]) -> EmailMessage:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, "sara@nordvik.example", subject
    message.set_content("Attached.")
    for name, data in files:
        message.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return message


def _sync(app, account_id: str) -> None:
    response = app.post(f"/api/mail/accounts/{account_id}/sync", json={"folder": "INBOX"})
    assert response.status_code == 200, response.text


BIG = b"%PDF-1.4\n" + b"0" * 40_000


def test_the_rule_is_off_until_turned_on(mail_app, account, synced, vault, mail_server) -> None:  # noqa: F811
    mail_server.deliver(_mail("Nordlicht Print <accounts@nordlicht-print.example>", "Invoice 2026-131", [("invoice-131.pdf", BIG)]))
    _sync(mail_app, account["id"])
    assert not (vault / "Attachments").exists()


def test_new_mail_from_everyone_is_saved_but_not_what_was_there_before(mail_app, account, vault, mail_server) -> None:  # noqa: F811
    _set(mailSaveAttachments="all", mailSaveFolder="Mail files")
    _sync(mail_app, account["id"])
    assert not (vault / "Mail files").exists(), "the first sync only brings in what was already there"
    mail_server.deliver(_mail("Nordlicht Print <accounts@nordlicht-print.example>", "Invoice 2026-131", [
        ("invoice-131.pdf", BIG), ("logo.png", b"\x89PNG" + b"0" * 2_000), ("setup.exe", b"MZ" + b"0" * 50_000),
        ("forecast.xlsm", b"PK" + b"0" * 50_000), ("photo.jpg", b"\xff\xd8" + b"0" * 60_000)]))
    _sync(mail_app, account["id"])
    assert sorted(p.name for p in (vault / "Mail files").iterdir()) == ["invoice-131.pdf", "photo.jpg"]
    assert (vault / "Mail files" / "invoice-131.pdf").read_bytes() == BIG
    _sync(mail_app, account["id"])
    assert len(list((vault / "Mail files").iterdir())) == 2, "a mail already seen is not saved again"
    status = mail_app.get("/api/mail/accounts").json()["settings"]["mailSave"]
    assert status["saved"] == 2 and status["last"].startswith("Vault/Mail files/") and status["lastAt"]


def test_only_the_listed_senders_when_the_rule_says_so(mail_app, account, synced, vault, mail_server) -> None:  # noqa: F811
    saved = mail_app.patch("/api/prefs", json={"mailSaveAttachments": "senders", "mailSaveFolder": "Vault/Invoices/",
                                               "mailSaveSenders": ["Accounts@Nordlicht-Print.example", "@birchwood-studio.example", ""]})
    assert saved.status_code == 200, saved.text
    prefs = saved.json()
    assert prefs["mailSaveFolder"] == "Invoices"
    assert prefs["mailSaveSenders"] == ["accounts@nordlicht-print.example", "@birchwood-studio.example"]
    mail_server.deliver(_mail("Nordlicht Print <accounts@nordlicht-print.example>", "Invoice 131", [("invoice-131.pdf", BIG)]))
    mail_server.deliver(_mail("Tomas Ek <tomas@mail.birchwood-studio.example>", "Proofs", [("proof.pdf", BIG)]))
    mail_server.deliver(_mail("Fjord Coffee <news@fjordcoffee.example>", "Roasts", [("menu.pdf", BIG)]))
    _sync(mail_app, account["id"])
    assert sorted(p.name for p in (vault / "Invoices").iterdir()) == ["invoice-131.pdf", "proof.pdf"]


def test_a_missing_vault_never_stops_the_sync(mail_app, account, synced, env, mail_server) -> None:  # noqa: F811
    _set(mailSaveAttachments="all")
    mail_server.deliver(_mail("Nordlicht Print <accounts@nordlicht-print.example>", "Invoice 131", [("invoice-131.pdf", BIG)]))
    response = mail_app.post(f"/api/mail/accounts/{account['id']}/sync", json={"folder": "INBOX"})
    assert response.status_code == 200
    subjects = [m["subject"] for m in mail_app.get("/api/mail/messages", params={"accountId": account["id"]}).json()["messages"]]
    assert "Invoice 131" in subjects


def test_mail_s_save_button_still_saves_into_attachments(mail_app, account, synced, vault) -> None:  # noqa: F811
    messages = mail_app.get("/api/mail/messages", params={"accountId": account["id"]}).json()["messages"]
    invoice = next(m for m in messages if m["subject"] == "Invoice 2026-114")
    kept = mail_app.post(f"/api/mail/messages/{invoice['id']}/attachments/1/keep").json()
    assert kept == {"ok": True, "path": "Attachments/items.csv", "name": "items.csv", "display": "Vault/Attachments/items.csv",
                    "entry": {"path": "Attachments/items.csv", "name": "items.csv"}}


def test_the_settings_refuse_folders_outside_the_vault_and_bad_senders(mail_app) -> None:  # noqa: F811
    for folder, message in (("../Desktop", "The folder has to be inside the Vault."), (".obsidian", "Obsidian's own folders cannot be used."),
                            ("C:/Projects/Invoices", "Use a folder inside the Vault, like Attachments or Invoices/2026."),
                            ("~/Downloads", "Use a folder inside the Vault, like Attachments or Invoices/2026.")):
        response = mail_app.patch("/api/prefs", json={"mailSaveFolder": folder})
        assert response.status_code == 400 and response.json()["error"]["message"] == message, folder
    bad = mail_app.patch("/api/prefs", json={"mailSaveSenders": ["sam at example"]})
    assert bad.status_code == 400 and bad.json()["error"]["message"] == "'sam at example' is not an address or a domain."
    assert mail_app.patch("/api/prefs", json={"mailSaveAttachments": "sometimes"}).status_code == 400


def test_risky_endings_and_sender_matching() -> None:
    assert mailsave.risky("Invoice.PDF.exe") and mailsave.risky("run.ps1") and mailsave.risky("page.html ") and mailsave.risky("q.xlsm")
    assert not mailsave.risky("invoice.pdf") and not mailsave.risky("q.xlsx") and not mailsave.risky("photos.zip")
    senders = mailsave.clean_senders("sam@example.com; @Acme.example\nacme.example\nsam@example.com")
    assert senders == ["sam@example.com", "@acme.example"]
    assert mailsave.sender_matches("SAM@example.com", senders) and mailsave.sender_matches("ap@billing.acme.example", senders)
    assert not mailsave.sender_matches("other@example.com", senders) and not mailsave.sender_matches("x@notacme.example", senders)
    with pytest.raises(BadRequest):
        mailsave.clean_senders(["@"])
    assert mailsave.clean_folder("") == "Attachments" and mailsave.clean_folder("Vault") == ""
    assert mailsave.clean_folder("\\Invoices\\2026\\") == "Invoices/2026"
