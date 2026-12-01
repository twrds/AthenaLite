"""Mail attachments saved into the Vault: by hand in Mail, by the model with
`mail_save_attachments`, and by the automatic rule as new mail arrives.

**One way to save.** `save()` writes one attachment into a folder, adding
" 2", " 3" to the name when it is taken, and tells the Vault index. Mail's
"Save to Vault" button, the chat tool and the rule all go through it.

**Never saved by the model or the rule: programs, scripts, web pages and
Office files with macros** (`risky()`). A file the app writes carries no
"downloaded from the internet" mark, so Windows and Office would open such a
file without their usual warning. The person can still save one by hand in
Mail.

**The rule** (`auto_save`) runs after a sync stores new mail in the inbox,
except an account's first sync, which only brings in what was already there.
Preferences: `mailSaveAttachments` is off, all (every sender) or senders
(only `mailSaveSenders`: addresses, or domains like @example.com), into
`mailSaveFolder` inside the Vault. Small pictures, such as the logos in
signatures, are left out. A failure is logged and never fails the sync.
"""

from __future__ import annotations

import logging
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from core.database import MailAccount, MailMessage, get_pref, now_ms, set_pref
from core.exceptions import AthenaError, BadRequest

log = logging.getLogger("athena.mailsave")

DEFAULT_FOLDER = "Attachments"
RULE_CHOICES = ("off", "all", "senders")
MAX_SENDERS = 100
#: Pictures smaller than this are taken for logos and signature images.
SMALL_PICTURE = 30_000
PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic")

#: Endings the model and the rule never save: programs, scripts, shortcuts,
#: disk images, web pages and Office files that carry macros.
RISKY = frozenset({
    ".exe", ".msi", ".msp", ".msix", ".appx", ".appxbundle", ".com", ".scr", ".pif", ".cpl", ".dll", ".sys", ".drv",
    ".bat", ".cmd", ".ps1", ".psm1", ".psd1", ".vbs", ".vbe", ".js", ".jse", ".mjs", ".wsf", ".wsh", ".wsc", ".hta",
    ".jar", ".lnk", ".url", ".scf", ".inf", ".reg", ".gadget", ".application", ".appref-ms", ".settingcontent-ms",
    ".sh", ".bash", ".zsh", ".command", ".app", ".pkg", ".dmg", ".iso", ".img", ".vhd", ".vhdx", ".py", ".pyw",
    ".html", ".htm", ".xht", ".xhtml", ".mht", ".mhtml", ".svg", ".shtml",
    ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".xlsb", ".pptm", ".potm", ".ppam", ".ppsm", ".sldm",
})


def risky(name: str) -> bool:
    """A program, script, web page or macro file, judged by its last ending."""
    suffix = PurePosixPath(str(name or "").replace("\\", "/").strip().rstrip(". ").lower()).suffix
    return suffix in RISKY


RISKY_NOTE = "Programs, scripts, web pages and Office files with macros are not saved this way. Save it by hand in Mail if you trust it."


# Where files go.


def clean_folder(raw: Any) -> str:
    """A folder inside the Vault, as a relative path with forward slashes.
    Refuses a path that leaves the Vault or points at Obsidian's own folders."""
    text = str(raw or "").strip().replace("\\", "/").strip("/")
    if text.lower() in ("", "vault"):
        return DEFAULT_FOLDER if text == "" else ""
    if text.lower().startswith("vault/"):
        text = text[6:]
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or text.startswith("~") or ":" in parts[0]:
        raise BadRequest("Use a folder inside the Vault, like Attachments or Invoices/2026.")
    if any(p == ".." for p in parts):
        raise BadRequest("The folder has to be inside the Vault.")
    if parts[0].lower() in (".obsidian", ".trash"):
        raise BadRequest("Obsidian's own folders cannot be used.")
    if len("/".join(parts)) > 200:
        raise BadRequest("That folder name is too long.")
    return "/".join(parts)


def unique_target(folder: Path, name: str) -> Path:
    """`folder/name`, or `name 2`, `name 3` when that is taken."""
    from src.mailsync import safe_filename

    target = folder / safe_filename(name)
    stem, suffix, number = target.stem, target.suffix, 2
    while target.exists():
        target = folder / f"{stem} {number}{suffix}"
        number += 1
    return target


def write(folder: Path, name: str, payload: bytes, *, vault: Path | None) -> dict[str, Any]:
    """Write the bytes under a free name in `folder` and tell the Vault index
    when it is in the Vault. Returns path (Vault-relative when it can be),
    name and display."""
    folder.mkdir(parents=True, exist_ok=True)
    target = unique_target(folder, name)
    target.write_bytes(payload)
    rel = ""
    if vault is not None:
        try:
            rel = target.resolve().relative_to(vault.resolve()).as_posix()
        except ValueError:
            rel = ""
    if rel:
        try:
            from src import vaultservice

            vaultservice.touch(rel)
        except Exception:  # noqa: BLE001  the index catches up on its next scan
            pass
    path = rel or str(target)
    return {"path": path, "name": target.name, "display": f"Vault/{rel}" if rel else str(target), "bytes": len(payload)}


def save(db: Session, account: MailAccount, message: MailMessage, index: int, folder: Path, *,
         vault: Path | None, keep: str = "new", guard: Any = None) -> dict[str, Any]:
    """One attachment of `message` written into `folder`."""
    from src import mailsync

    name, _mime, payload = mailsync.attachment_bytes(db, account, message, index, guard=guard, keep=keep)
    return write(folder, name, payload, vault=vault)


def vault_of(db: Session) -> Path:
    raw = get_pref(db, "vaultPath")
    if not raw or not Path(raw).is_dir():
        raise BadRequest("Choose a Vault first, in Settings, General.")
    return Path(raw)


def listed(message: MailMessage) -> list[dict[str, Any]]:
    """The message's attachments as the sync listed them: index, name, type, bytes."""
    rows = message.loads(message.attachments_json, []) or []
    return [{"index": i, "name": str(a.get("name") or "attachment"), "type": str(a.get("type") or ""), "bytes": int(a.get("bytes") or 0)}
            for i, a in enumerate(rows) if isinstance(a, dict)]


# The rule.


def rule(db: Session) -> dict[str, Any]:
    choice = get_pref(db, "mailSaveAttachments", "off")
    senders = get_pref(db, "mailSaveSenders", []) or []
    folder = get_pref(db, "mailSaveFolder", DEFAULT_FOLDER) or DEFAULT_FOLDER
    return {"choice": choice if choice in RULE_CHOICES else "off", "senders": [str(s) for s in senders if str(s).strip()],
            "folder": str(folder)}


def clean_senders(value: Any) -> list[str]:
    """Addresses or domains (sam@example.com, @example.com, example.com), lower case, once each."""
    if isinstance(value, str):
        value = [part for chunk in value.splitlines() for part in chunk.replace(";", ",").split(",")]
    if not isinstance(value, list):
        raise BadRequest("List addresses or domains.")
    out: list[str] = []
    for item in value:
        text = str(item or "").strip().strip("<>").lower()
        if not text:
            continue
        local, _, domain = text.rpartition("@")
        good_domain = "." in domain and not domain.startswith(".") and not domain.endswith(".") and "@" not in domain
        if " " in text or not good_domain or "@" in local:
            raise BadRequest(f"'{item}' is not an address or a domain.")
        text = f"{local}@{domain}" if local else f"@{domain}"
        if text not in out:
            out.append(text)
    if len(out) > MAX_SENDERS:
        raise BadRequest(f"List at most {MAX_SENDERS} senders.")
    return out


def sender_matches(address: str, senders: list[str]) -> bool:
    address = str(address or "").strip().lower()
    if "@" not in address:
        return False
    domain = address.rsplit("@", 1)[1]
    for sender in senders:
        if sender.startswith("@"):
            # @example.com also takes mail from a subdomain, like billing.example.com.
            if domain == sender[1:] or domain.endswith("." + sender[1:]):
                return True
        elif address == sender:
            return True
    return False


def wanted(item: dict[str, Any]) -> bool:
    """Whether the rule saves this attachment: not risky, not a small picture."""
    name = item.get("name") or ""
    if risky(name):
        return False
    small = 0 < int(item.get("bytes") or 0) < SMALL_PICTURE
    return not (small and PurePosixPath(name.lower()).suffix in PICTURE_TYPES)


def auto_save(db: Session, account: MailAccount, rows: list[MailMessage]) -> int:
    """Save the attachments of newly arrived mail, as the rule says. Returns
    how many files were saved."""
    setting = rule(db)
    if setting["choice"] == "off" or not rows:
        return 0
    if setting["choice"] == "senders" and not setting["senders"]:
        return 0
    try:
        vault = vault_of(db)
        folder = vault / clean_folder(setting["folder"])
    except AthenaError as exc:
        log.info("attachments not saved: %s", exc.message)
        return 0
    from src import mailsync

    keep = mailsync.keep_setting(mailsync.mail_prefs(db))
    guard = mailsync.guard_for(db)
    saved, last = 0, ""
    for message in rows:
        if setting["choice"] == "senders" and not sender_matches(message.from_address or "", setting["senders"]):
            continue
        for item in listed(message):
            if not wanted(item):
                continue
            try:
                out = save(db, account, message, item["index"], folder, vault=vault, keep=keep, guard=guard)
            except Exception:  # noqa: BLE001  one attachment never stops the rest, nor the sync
                log.exception("saving an attachment of %s failed", message.id)
                continue
            saved += 1
            last = out["display"]
    if saved:
        stats = dict(get_pref(db, "mailSaveStats", {}) or {})
        set_pref(db, "mailSaveStats", {"saved": int(stats.get("saved") or 0) + saved, "lastAt": now_ms(), "last": last})
        db.commit()
    return saved


def status(db: Session) -> dict[str, Any]:
    stats = get_pref(db, "mailSaveStats", {}) or {}
    return {"saved": int(stats.get("saved") or 0), "lastAt": stats.get("lastAt"), "last": str(stats.get("last") or "")}
