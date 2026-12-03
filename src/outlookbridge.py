"""Outlook on this PC: mail read and written through classic Outlook.

For a work mailbox where IMAP and app passwords are switched off, Project Athena
can use the Outlook that is already signed in on this Windows PC. It talks to
Outlook's object model over COM (pywin32): no password, no sign-in of its own,
no macros, and no change to Outlook's settings or rules. Mail it reads becomes
an ordinary RFC 822 message and goes through the same parser and store as IMAP
mail (`src/outlookmail.py` does that part), so the Mail page cannot tell them
apart.

Decisions worth knowing before changing anything.

**One thread does all COM work.** COM objects belong to the thread that made
them (an Outlook object handed to another thread fails or hangs), so every
call runs on one worker thread that called `pythoncom.CoInitialize()`. Only
plain data (strings, numbers, bytes) crosses back. `run()` waits for a call
from any thread; `arun()` awaits it from the event loop.

**Sending only goes where the app already sends from.** `send()` is called by
the outbox in `src/mailwork.py` once a message's undo window has passed, and a
row only reaches the outbox through the page's Send or a chat tool that asked
first. Nothing else here sends.

**Outlook is asked, never assumed.** `status()` says in a short sentence why
it cannot be used (not Windows, no pywin32, no classic Outlook, Outlook not
answering). The new Outlook and Outlook for Mac have no COM object model.

`python -m src.outlookbridge check` shows what the bridge sees, and changes
nothing. `ATHENA_LITE_FAKE_OUTLOOK=1` swaps in the stand-in from
`tests/fake_outlook.py`, to try this on a Mac.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import datetime as dt
import email.policy
import importlib.util
import logging
import mimetypes
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from email.message import EmailMessage
from email.parser import HeaderParser
from email.utils import format_datetime, formataddr
from pathlib import Path
from typing import Any

from core.exceptions import AthenaError

log = logging.getLogger("athena.outlook")

OFF_WINDOWS = "Outlook on this PC needs Windows and classic Outlook."
NO_PYWIN32 = "Outlook on this PC needs pywin32. Install the app's requirements again."
NOT_INSTALLED = "Classic Outlook is not installed on this PC."
NOT_REACHABLE = "Classic Outlook did not answer. Open Outlook and try again."
TIMED_OUT = "Outlook did not answer in time. Check Outlook for an open dialog."

#: The longest one call waits for Outlook. A security prompt left open blocks it.
CALL_TIMEOUT = 180.0

# Outlook's numbers.
OL_MAIL_ITEM = 43
OL_FOLDER_DELETED, OL_FOLDER_OUTBOX, OL_FOLDER_SENT, OL_FOLDER_INBOX = 3, 4, 5, 6
OL_FOLDER_DRAFTS, OL_FOLDER_JUNK = 16, 23
OL_FOLDER_CONFLICTS, OL_FOLDER_SYNC_ISSUES, OL_FOLDER_LOCAL_FAILURES, OL_FOLDER_SERVER_FAILURES = 19, 20, 21, 22
OL_FOLDER_RSS = 25
OL_FLAG_MARKED = 2
OL_TO, OL_CC, OL_BCC = 1, 2, 3
OL_BY_VALUE = 1
OL_FORMAT_PLAIN = 1

#: Default folders and the role the Mail page gives each.
ROLES = {OL_FOLDER_INBOX: "inbox", OL_FOLDER_SENT: "sent", OL_FOLDER_DRAFTS: "drafts", OL_FOLDER_DELETED: "trash",
         OL_FOLDER_JUNK: "junk"}
#: Default folders that hold mail items but are not mail a person reads.
HIDDEN_DEFAULTS = (OL_FOLDER_OUTBOX, OL_FOLDER_CONFLICTS, OL_FOLDER_SYNC_ISSUES, OL_FOLDER_LOCAL_FAILURES,
                   OL_FOLDER_SERVER_FAILURES, OL_FOLDER_RSS)
#: The same by name, for stores whose default folders cannot be asked for.
HIDDEN_NAMES = {"calendar", "contacts", "tasks", "notes", "journal", "rss feeds", "rss subscriptions", "sync issues",
                "conversation history", "outbox", "conversation action settings", "quick step settings", "yammer root",
                "externalcontacts", "personmetadata", "social activity notifications", "files", "search folders"}

PROP = "http://schemas.microsoft.com/mapi/proptag/"
PR_INTERNET_MESSAGE_ID = PROP + "0x1035001F"
PR_IN_REPLY_TO_ID = PROP + "0x1042001F"
PR_INTERNET_REFERENCES = PROP + "0x1039001F"
PR_TRANSPORT_MESSAGE_HEADERS = PROP + "0x007D001F"
PR_SMTP_ADDRESS = PROP + "0x39FE001F"
PR_SENDER_SMTP_ADDRESS = PROP + "0x5D01001F"
PR_ATTACH_CONTENT_ID = PROP + "0x3712001F"
PR_ATTACH_MIME_TAG = PROP + "0x370E001F"
PR_ATTACHMENT_HIDDEN = PROP + "0x7FFE000B"
PR_LAST_VERB_EXECUTED = PROP + "0x10810003"
#: PR_LAST_VERB_EXECUTED values for "replied" and "replied to all".
REPLIED = (102, 103)

#: The most items one change filter brings in.
MAX_CHANGED = 500
#: Folders walked at most, and how deep.
MAX_FOLDERS = 400
MAX_DEPTH = 10

# Sizes follow IMAP mail: the same caps as `src/mail.py`.
MAX_INLINE_BYTES = 1_000_000
MAX_INLINE_TOTAL = 4_000_000
MAX_ATTACHMENT_BYTES = 25_000_000


class OutlookError(AthenaError):
    """Outlook could not be used, or refused a call. The message says why."""

    kind = "outlook"
    status_code = 502


# ─────────────────────────────── The COM thread ───────────────────────────────


class ComThread:
    """One worker thread for every COM call. `init` runs on it first and
    `done` when it stops. A daemon thread: an Outlook stuck on a dialog must
    not keep the app from quitting."""

    def __init__(self, init: Callable[[], None] | None = None, done: Callable[[], None] | None = None) -> None:
        self._init_fn = init
        self._done_fn = done
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.ident: int | None = None

    def _loop(self, jobs: queue.SimpleQueue[Any]) -> None:
        self.ident = threading.get_ident()
        if self._init_fn is not None:
            try:
                self._init_fn()
            except Exception as exc:  # noqa: BLE001  every call then reports it
                log.warning("COM could not start: %s", type(exc).__name__)
        while True:
            job = jobs.get()
            if job is None:
                break
            future, fn, args = job
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001  handed to the caller
                future.set_exception(exc)
        if self._done_fn is not None:
            with contextlib.suppress(Exception):
                self._done_fn()

    def submit(self, fn: Callable[..., Any], *args: Any) -> concurrent.futures.Future:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._queue = queue.SimpleQueue()
                self._thread = threading.Thread(target=self._loop, args=(self._queue,), name="outlook-com", daemon=True)
                self._thread.start()
            future: concurrent.futures.Future = concurrent.futures.Future()
            self._queue.put((future, fn, args))
            return future

    def run(self, fn: Callable[..., Any], *args: Any, timeout: float | None = CALL_TIMEOUT) -> Any:
        """Run `fn(*args)` on the COM thread and wait for it."""
        if threading.get_ident() == self.ident:
            return fn(*args)
        future = self.submit(fn, *args)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError as exc:
            raise OutlookError(TIMED_OUT) from exc

    async def arun(self, fn: Callable[..., Any], *args: Any, timeout: float | None = CALL_TIMEOUT) -> Any:
        """Await `fn(*args)` on the COM thread."""
        future = asyncio.wrap_future(self.submit(fn, *args))
        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as exc:
            raise OutlookError(TIMED_OUT) from exc

    def shutdown(self) -> None:
        with self._lock:
            if self._thread is not None:
                self._queue.put(None)
            self._thread = None


# ─────────────────────────────── Small helpers ───────────────────────────────


def each(collection: Any) -> Iterator[Any]:
    """The members of a COM collection, 1-based as COM counts."""
    try:
        count = int(collection.Count)
    except Exception:  # noqa: BLE001  a collection Outlook will not count is empty to us
        return
    for index in range(1, count + 1):
        try:
            yield collection.Item(index)
        except Exception:  # noqa: BLE001  one member gone since counting
            continue


def prop(target: Any, name: str) -> Any:
    """One MAPI property by its DASL name, or None."""
    try:
        return target.PropertyAccessor.GetProperty(name)
    except Exception:  # noqa: BLE001  most properties are optional
        return None


def attr(target: Any, name: str, default: Any = None) -> Any:
    try:
        value = getattr(target, name)
    except Exception:  # noqa: BLE001  COM raises for properties a given item lacks
        return default
    return default if value is None else value


def to_local(value: Any) -> dt.datetime | None:
    """An Outlook date as a naive local time.

    Outlook gives local times. pywin32 hands them over marked as UTC, which
    they are not, so the zone is dropped rather than converted."""
    if value is None:
        return None
    try:
        return dt.datetime(value.year, value.month, value.day, value.hour, value.minute, value.second)
    except (AttributeError, ValueError, TypeError):
        return None


def to_ms(value: Any) -> int | None:
    local = to_local(value)
    if local is None or local.year < 1980 or local.year > 4000:
        return None
    return int(local.timestamp() * 1000)


#: Date forms `Restrict` may read. Outlook reads dates in the PC's regional
#: format, so a US date on a Swedish PC can be misread without any error
#: (03/04 as the 3rd of April). `probe_date_form` finds the one this Outlook
#: reads correctly, once, and `restrict_dates` then uses only that one.
DATE_FORMS = ("%m/%d/%Y %I:%M %p", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%d.%m.%Y %H:%M")
DATE_FORM: dict[str, Any] = {"checked": False, "form": None}


def restrict_dates(ms: int) -> list[str]:
    """A time as `Restrict` should get it. Empty when no form was understood,
    so callers fall back to reading the newest mail."""
    local = dt.datetime.fromtimestamp(ms / 1000)
    if DATE_FORM["checked"]:
        return [local.strftime(DATE_FORM["form"])] if DATE_FORM["form"] else []
    return [local.strftime(form) for form in DATE_FORMS[:2]]


def probe_date_form(items_source: Callable[[], Any], now: dt.datetime | None = None) -> str | None:
    """The date form this Outlook reads correctly, or None.

    Counts the mail received since a cutoff by walking the folder, then asks
    `Restrict` for the same with each form and keeps the first that agrees.
    The cutoff is a day after the 12th, so a day/month mix-up cannot pass."""
    cutoff = ((now or dt.datetime.now()) - dt.timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    while not 13 <= cutoff.day <= 28:
        cutoff -= dt.timedelta(days=1)
    items = items_source()
    items.Sort("[ReceivedTime]", True)
    expected = 0
    for item in _walk_items(items):
        if int(attr(item, "Class", 0) or 0) != OL_MAIL_ITEM:
            continue
        received = to_local(attr(item, "ReceivedTime", None))
        if received is None:
            continue
        if received < cutoff:
            break
        expected += 1
        if expected > 2000:
            break
    for form in DATE_FORMS:
        try:
            found = items_source().Restrict(f"[ReceivedTime] >= '{cutoff.strftime(form)}'")
            count = sum(1 for item in _walk_items(found) if int(attr(item, "Class", 0) or 0) == OL_MAIL_ITEM)
        except Exception:  # noqa: BLE001  a form this Outlook does not read
            continue
        if count == expected:
            return form
    return None


def restrict(items: Any, field: str, op: str, ms: int) -> Any | None:
    """`items.Restrict("[field] op 'date'")`, trying each date form. None when
    Outlook takes none of them."""
    for when in restrict_dates(ms):
        try:
            return items.Restrict(f"[{field}] {op} '{when}'")
        except Exception:  # noqa: BLE001  a date form this Outlook does not read
            continue
    return None


def _text(value: Any) -> str:
    """Text from Outlook, safe to write out. Outlook can hold half of an emoji
    (a lone UTF-16 surrogate), which no encoder accepts; it becomes the
    unknown-character mark, and whole pairs stay as they are."""
    text = str(value or "")
    if any("\ud800" <= ch <= "\udfff" for ch in text):
        text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return text


def _clean_header(value: Any) -> str:
    return " ".join(_text(value).split())


def _address(name: str, address: str) -> str:
    """One address for a header. `formataddr` refuses letters like å in the
    address itself, which work mail has; the message is built in UTF-8 mode,
    so those are written as they are."""
    try:
        return formataddr((name, address))
    except UnicodeEncodeError:
        name = name.replace("\\", "").replace('"', "")
        return f'"{name}" <{address}>' if name else f"<{address}>"


def _safe_name(name: str) -> str:
    base = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", str(name or "attachment")).strip(" .") or "attachment"
    return base[:120]


def smtp_of_entry(entry: Any, fallback: str = "") -> str:
    """The SMTP address of an address entry: an Exchange person's primary
    address, else what the entry says."""
    if entry is None:
        return fallback
    kind = str(attr(entry, "Type", "") or "").upper()
    if kind == "EX":
        for getter in ("GetExchangeUser", "GetExchangeDistributionList"):
            with contextlib.suppress(Exception):
                found = getattr(entry, getter)()
                address = str(attr(found, "PrimarySmtpAddress", "") or "") if found is not None else ""
                if address:
                    return address
        smtp = prop(entry, PR_SMTP_ADDRESS)
        if smtp:
            return str(smtp)
        return fallback
    address = str(attr(entry, "Address", "") or "")
    return address if "@" in address else fallback


def sender_of(item: Any) -> tuple[str, str]:
    name = _clean_header(attr(item, "SenderName", ""))
    fallback = str(attr(item, "SenderEmailAddress", "") or "")
    address = ""
    if str(attr(item, "SenderEmailType", "") or "").upper() == "EX":
        address = smtp_of_entry(attr(item, "Sender"), "")
        if not address:
            address = str(prop(item, PR_SENDER_SMTP_ADDRESS) or "")
    if not address:
        address = str(prop(item, PR_SENDER_SMTP_ADDRESS) or "") or (fallback if "@" in fallback else "")
    return name, address


def recipients_of(item: Any) -> dict[int, list[tuple[str, str]]]:
    out: dict[int, list[tuple[str, str]]] = {OL_TO: [], OL_CC: [], OL_BCC: []}
    for recipient in each(attr(item, "Recipients")):
        kind = int(attr(recipient, "Type", OL_TO) or OL_TO)
        name = _clean_header(attr(recipient, "Name", ""))
        address = str(prop(recipient, PR_SMTP_ADDRESS) or "")
        if not address:
            address = smtp_of_entry(attr(recipient, "AddressEntry"), str(attr(recipient, "Address", "") or ""))
        if "@" not in address:
            address = ""
        out.setdefault(kind, []).append((name if name != address else "", address))
    return out


def _address_line(people: list[tuple[str, str]]) -> str:
    return ", ".join(_address(name, address) if address else name for name, address in people if address or name)


def threading_headers(item: Any) -> dict[str, str]:
    """Message-ID, In-Reply-To and References: the properties first, then the
    transport headers of mail that came from outside."""
    found = {
        "Message-ID": _clean_header(prop(item, PR_INTERNET_MESSAGE_ID)),
        "In-Reply-To": _clean_header(prop(item, PR_IN_REPLY_TO_ID)),
        "References": _clean_header(prop(item, PR_INTERNET_REFERENCES)),
    }
    if not all(found.values()):
        raw = prop(item, PR_TRANSPORT_MESSAGE_HEADERS)
        if raw:
            with contextlib.suppress(Exception):
                headers = HeaderParser(policy=email.policy.compat32).parsestr(str(raw))
                for key in found:
                    if not found[key] and headers.get(key):
                        found[key] = _clean_header(headers.get(key))
    return {key: value for key, value in found.items() if value}


def classify(item: Any, html: str) -> list[dict[str, Any]]:
    """The item's attachments, in order, each marked inline or not.

    Inline means an image with a Content-ID that the HTML points at; it is
    part of the layout. Everything else is a file, listed by its position
    among the files. Reading and fetching later use this one rule, so file 2
    is file 2 both times."""
    lowered = (html or "").lower()
    out: list[dict[str, Any]] = []
    files = 0
    for position, attachment in enumerate(each(attr(item, "Attachments")), start=1):
        name = str(attr(attachment, "FileName", "") or attr(attachment, "DisplayName", "") or "attachment")
        cid = _clean_header(prop(attachment, PR_ATTACH_CONTENT_ID)).strip("<>")
        mime = _clean_header(prop(attachment, PR_ATTACH_MIME_TAG)).lower() or (mimetypes.guess_type(name)[0] or "application/octet-stream")
        inline = bool(cid) and mime.startswith("image/") and f"cid:{cid.lower()}" in lowered
        out.append({"att": attachment, "position": position, "name": name, "cid": cid, "mime": mime, "inline": inline,
                    "size": int(attr(attachment, "Size", 0) or 0), "file": None if inline else files})
        if not inline:
            files += 1
    return out


def save_bytes(attachment: Any, folder: Path, name: str) -> bytes | None:
    """An attachment's bytes, through a file in `folder` that is removed at once."""
    path = folder / f"{os.getpid()}-{threading.get_ident()}-{_safe_name(name)}"
    try:
        attachment.SaveAsFile(str(path))
        return path.read_bytes()
    except Exception as exc:  # noqa: BLE001  linked or OLE attachments cannot be saved
        log.info("an attachment could not be saved: %s", type(exc).__name__)
        return None
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def build_message(item: Any, *, with_files: bool, folder: Path) -> tuple[bytes, list[int]]:
    """The item as an RFC 822 message, and the real size of each file
    attachment (one that is not carried has an empty part, so its size is
    given here)."""
    name, address = sender_of(item)
    people = recipients_of(item)
    # UTF-8 mode: the app's own parser reads it, and addresses may hold any letter.
    message = EmailMessage(policy=email.policy.SMTPUTF8)
    message["From"] = _address(name, address) if address else (name or "unknown")
    if people.get(OL_TO):
        message["To"] = _address_line(people[OL_TO])
    if people.get(OL_CC):
        message["Cc"] = _address_line(people[OL_CC])
    message["Subject"] = _clean_header(attr(item, "Subject", ""))
    when = to_local(attr(item, "ReceivedTime")) or to_local(attr(item, "SentOn"))
    if when is not None:
        message["Date"] = format_datetime(when.astimezone())
    for key, value in threading_headers(item).items():
        message[key] = value

    html = ""
    if int(attr(item, "BodyFormat", 2) or 2) != OL_FORMAT_PLAIN:
        html = _text(attr(item, "HTMLBody", ""))
    text = _text(attr(item, "Body", ""))
    message.set_content(text.replace("\r\n", "\n") or " ")
    if html.strip():
        message.add_alternative(html, subtype="html")

    parts = classify(item, html)
    html_part = message.get_body(("html",)) if html.strip() else None
    total = 0
    for entry in parts:
        if not entry["inline"] or html_part is None:
            continue
        if entry["size"] > MAX_INLINE_BYTES + 4096 or total >= MAX_INLINE_TOTAL:
            continue
        data = save_bytes(entry["att"], folder, entry["name"])
        if not data or len(data) > MAX_INLINE_BYTES or total + len(data) > MAX_INLINE_TOTAL:
            continue
        total += len(data)
        maintype, _, subtype = entry["mime"].partition("/")
        html_part.add_related(data, maintype=maintype, subtype=subtype or "octet-stream", cid=f"<{entry['cid']}>",
                              filename=_text(entry["name"]), disposition="inline")
    sizes: list[int] = []
    for entry in parts:
        if entry["inline"] and html_part is not None:
            continue
        data = b""
        if with_files and entry["size"] <= MAX_ATTACHMENT_BYTES + 4096:
            data = save_bytes(entry["att"], folder, entry["name"]) or b""
            if len(data) > MAX_ATTACHMENT_BYTES:
                data = b""
        maintype, _, subtype = entry["mime"].partition("/")
        message.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream",
                               filename=_text(entry["name"]))
        sizes.append(len(data) if data else max(0, entry["size"]))
    return message.as_bytes(), sizes


def brief(item: Any) -> dict[str, Any]:
    """What a pass needs of an item without reading its body."""
    verb = prop(item, PR_LAST_VERB_EXECUTED)
    return {
        "entryId": str(item.EntryID),
        "seen": not bool(attr(item, "UnRead", False)),
        "flagged": int(attr(item, "FlagStatus", 0) or 0) == OL_FLAG_MARKED,
        "answered": int(verb or 0) in REPLIED,
        "receivedMs": to_ms(attr(item, "ReceivedTime")) or to_ms(attr(item, "SentOn")),
    }


def _insert_top(html: str, fragment: str) -> str:
    """Put what was written above the quoted part of a reply or forward."""
    match = re.search(r"(?is)<body[^>]*>", html or "")
    if match is None:
        return fragment + (html or "")
    return html[:match.end()] + fragment + html[match.end():]


#: How the Mail page's composer quotes: "On <date>, <name> wrote:" over a
#: blockquote, or a forwarded-message header.
_OWN_QUOTE = re.compile(r"(?is)wrote:\s*(?:<[^>]+>\s*)*<blockquote|-{5,}\s*Forwarded message\s*-{5,}")


def has_own_quote(html: str) -> bool:
    """Whether the composed message already quotes the original."""
    return bool(_OWN_QUOTE.search(html or ""))


def _fragment(html: str, text: str) -> str:
    """The inside of the composed document's body, or the text as HTML."""
    if (html or "").strip():
        match = re.search(r"(?is)<body[^>]*>(.*)</body>", html)
        return match.group(1) if match else html
    import html as html_module

    return "<div>" + html_module.escape(text or "").replace("\n", "<br>") + "</div>"


# ─────────────────────────────── The bridge ───────────────────────────────


def _load_fake() -> Callable[[], Any]:
    """The stand-in's `Application`, loaded by path. Only for
    `ATHENA_LITE_FAKE_OUTLOOK=1`."""
    path = Path(__file__).resolve().parent.parent / "tests" / "fake_outlook.py"
    spec = importlib.util.spec_from_file_location("athena_fake_outlook", path)
    if spec is None or spec.loader is None:
        raise OutlookError("The Outlook stand-in is missing.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.Application


def fake_requested() -> bool:
    return os.environ.get("ATHENA_LITE_FAKE_OUTLOOK", "").strip().lower() in {"1", "true", "yes", "on"}


def _real_application() -> Any:
    import win32com.client

    try:
        return win32com.client.GetActiveObject("Outlook.Application")
    except Exception:  # noqa: BLE001  not running yet: Dispatch starts it with the default profile
        return win32com.client.Dispatch("Outlook.Application")


def _default_temp_root() -> Path:
    from core import config

    return config.settings.data_dir / "outlook-temp"


class OutlookBridge:
    """Outlook through COM, on one thread. `application_factory` makes the
    `Outlook.Application` object; by default the real one."""

    def __init__(self, application_factory: Callable[[], Any] | None = None, *,
                 temp_root: Callable[[], Path] | None = None) -> None:
        self._factory = application_factory
        self._real = application_factory is None
        self._temp_root = temp_root or _default_temp_root
        self.thread = ComThread(init=self._co_initialize if self._real else None,
                                done=self._co_uninitialize if self._real else None)
        self._app: Any = None
        self._ns: Any = None
        #: Per store: folder path to EntryID, from the last walk.
        self._paths: dict[str, dict[str, str]] = {}

    # Setup, on the COM thread.

    def _co_initialize(self) -> None:
        with contextlib.suppress(ImportError):
            import pythoncom

            pythoncom.CoInitialize()

    def _co_uninitialize(self) -> None:
        self._reset()
        with contextlib.suppress(ImportError):
            import pythoncom

            pythoncom.CoUninitialize()

    def _blocked(self) -> str:
        """Why this PC cannot use Outlook at all, or ""."""
        if not self._real:
            return ""
        if sys.platform != "win32":
            return OFF_WINDOWS
        try:
            import pythoncom  # noqa: F401
            import win32com.client  # noqa: F401
        except ImportError:
            return NO_PYWIN32
        try:
            import pywintypes

            pywintypes.IID("Outlook.Application")
        except Exception:  # noqa: BLE001  no ProgID: classic Outlook is not installed
            return NOT_INSTALLED
        return ""

    def _namespace(self) -> Any:
        if self._ns is None:
            factory = self._factory or _real_application
            self._app = factory()
            self._ns = self._app.GetNamespace("MAPI")
        return self._ns

    def _reset(self) -> None:
        self._app = None
        self._ns = None
        self._paths.clear()

    def _call(self, op: Callable[..., Any], *args: Any) -> Any:
        """Run one operation on this thread, reconnecting once if Outlook went away."""
        blocked = self._blocked()
        if blocked:
            raise OutlookError(blocked)
        for attempt in (1, 2):
            try:
                return op(self._namespace(), *args)
            except OutlookError:
                raise
            except Exception as exc:  # noqa: BLE001  COM errors carry no useful type
                self._reset()
                if attempt == 2 or not _looks_disconnected(exc):
                    log.info("outlook call failed: %s", type(exc).__name__)
                    raise OutlookError(_explain(exc)) from exc
        raise OutlookError(NOT_REACHABLE)  # pragma: no cover, the loop returns or raises

    def run(self, op: Callable[..., Any], *args: Any) -> Any:
        return self.thread.run(self._call, op, *args)

    async def arun(self, op: Callable[..., Any], *args: Any) -> Any:
        return await self.thread.arun(self._call, op, *args)

    def _temp(self) -> Path:
        root = self._temp_root()
        root.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(root, 0o700)
        return Path(tempfile.mkdtemp(prefix="pass-", dir=root))

    # Stores and folders.

    def _stores(self, ns: Any) -> list[dict[str, str]]:
        addresses: dict[str, str] = {}
        for account in each(attr(ns, "Accounts")):
            with contextlib.suppress(Exception):
                addresses[str(account.DeliveryStore.StoreID)] = str(attr(account, "SmtpAddress", "") or "")
        out: list[dict[str, str]] = []
        # Not through `attr`: a dead connection must raise here, not look like no mailboxes.
        stores = list(each(ns.Stores))
        if not stores:
            stores = [attr(root, "Store") for root in each(attr(ns, "Folders"))]
        for store in stores:
            if store is None:
                continue
            store_id = str(attr(store, "StoreID", "") or "")
            name = str(attr(store, "DisplayName", "") or "")
            address = addresses.get(store_id) or (name if "@" in name else "")
            if store_id:
                out.append({"id": store_id, "name": name, "address": address})
        return out

    def _store(self, ns: Any, store_id: str) -> Any:
        for store in each(attr(ns, "Stores")):
            if str(attr(store, "StoreID", "")) == store_id:
                return store
        for root in each(attr(ns, "Folders")):
            store = attr(root, "Store")
            if store is not None and str(attr(store, "StoreID", "")) == store_id:
                return store
        raise OutlookError("That mailbox is not open in Outlook any more. Add it in Outlook, then try again.")

    def _defaults(self, store: Any) -> dict[int, str]:
        out: dict[int, str] = {}
        for number in (*ROLES, *HIDDEN_DEFAULTS):
            with contextlib.suppress(Exception):
                out[number] = str(store.GetDefaultFolder(number).EntryID)
        return out

    def _walk(self, ns: Any, store_id: str) -> list[dict[str, Any]]:
        store = self._store(ns, store_id)
        defaults = self._defaults(store)
        role_of = {defaults[n]: role for n, role in ROLES.items() if n in defaults}
        hidden = {defaults[n] for n in HIDDEN_DEFAULTS if n in defaults}
        found: list[dict[str, Any]] = []

        def visit(folder: Any, prefix: str, depth: int) -> None:
            for child in each(attr(folder, "Folders")):
                if len(found) >= MAX_FOLDERS:
                    return
                entry_id = str(attr(child, "EntryID", "") or "")
                name = str(attr(child, "Name", "") or "")
                if int(attr(child, "DefaultItemType", 0) or 0) != 0 or entry_id in hidden:
                    continue
                if depth == 0 and name.strip().lower() in HIDDEN_NAMES and entry_id not in role_of:
                    continue
                role = role_of.get(entry_id, "")
                if role == "inbox":
                    path, label = "INBOX", "Inbox"
                else:
                    path = f"{prefix}/{name}" if prefix else name
                    label = path.replace("INBOX/", "Inbox/", 1) if path.startswith("INBOX/") else path
                if not role and depth == 0 and name.strip().lower() == "archive":
                    role = "archive"
                found.append({"name": path, "label": label, "role": "" if role == "inbox" else role,
                              "depth": label.count("/"), "selectable": True, "entryId": entry_id,
                              "unread": int(attr(child, "UnReadItemCount", 0) or 0)})
                if depth < MAX_DEPTH:
                    visit(child, path, depth + 1)

        visit(store.GetRootFolder(), "", 0)
        found.sort(key=lambda f: (f["name"] != "INBOX", not f["name"].startswith("INBOX/"), f["name"].lower()))
        self._paths[store_id] = {f["name"]: f["entryId"] for f in found}
        return found

    def _folder(self, ns: Any, store_id: str, path: str) -> Any:
        entry_id = self._paths.get(store_id, {}).get(path)
        if entry_id:
            with contextlib.suppress(Exception):
                return ns.GetFolderFromID(entry_id, store_id)
        entry_id = {f["name"]: f["entryId"] for f in self._walk(ns, store_id)}.get(path)
        if not entry_id:
            raise OutlookError(f"Outlook has no folder '{path}' in this mailbox.")
        return ns.GetFolderFromID(entry_id, store_id)

    def _item(self, ns: Any, store_id: str, entry_id: str) -> Any:
        try:
            return ns.GetItemFromID(entry_id, store_id)
        except Exception as exc:  # noqa: BLE001
            raise OutlookError("Outlook no longer has that message. Sync the folder to bring the list up to date.") from exc

    # Reading.

    def _read(self, ns: Any, store_id: str, path: str, limit: int, since_ms: int | None, known: set[str],
              with_files: bool) -> dict[str, Any]:
        self._ensure_date_form(ns)
        folder = self._folder(ns, store_id, path)
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        total = int(items.Count)
        window: list[dict[str, Any]] = []
        wanted: dict[str, Any] = {}
        oldest: int | None = None
        item = items.GetFirst()
        while item is not None and len(window) < max(1, limit):
            if int(attr(item, "Class", 0) or 0) == OL_MAIL_ITEM:
                info = brief(item)
                window.append(info)
                if info["entryId"] not in known:
                    wanted[info["entryId"]] = item
                if info["receivedMs"] is not None:
                    oldest = info["receivedMs"] if oldest is None else min(oldest, info["receivedMs"])
            item = items.GetNext()
        # Nothing after the window: it covers the whole folder.
        complete = item is None or (int(attr(item, "Class", 0) or 0) != OL_MAIL_ITEM and _rest_is_empty(items))
        changed: list[dict[str, Any]] = []
        if since_ms:
            view = restrict(folder.Items, "LastModificationTime", ">", since_ms)
            if view is not None:
                for count, item in enumerate(_walk_items(view)):
                    if count >= MAX_CHANGED:
                        break
                    if int(attr(item, "Class", 0) or 0) != OL_MAIL_ITEM:
                        continue
                    modified = to_ms(attr(item, "LastModificationTime"))
                    if modified is not None and modified <= since_ms:
                        continue
                    info = brief(item)
                    changed.append(info)
                    if info["entryId"] not in known:
                        wanted.setdefault(info["entryId"], item)
        messages = self._build(wanted, with_files)
        return {"folderId": str(attr(folder, "EntryID", "") or ""), "total": total, "window": window,
                "complete": complete, "oldestMs": oldest, "changed": changed, "messages": messages}

    def _build(self, wanted: dict[str, Any], with_files: bool) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if not wanted:
            return out
        temp = self._temp()
        try:
            for entry_id, item in wanted.items():
                try:
                    raw, sizes = build_message(item, with_files=with_files, folder=temp)
                except Exception as exc:  # noqa: BLE001  one odd item must not cost the others
                    log.warning("an Outlook item could not be read: %s: %s", type(exc).__name__, str(exc)[:200])
                    continue
                out[entry_id] = {"raw": raw, "sizes": sizes, **brief(item)}
        finally:
            shutil.rmtree(temp, ignore_errors=True)
        return out

    def _older(self, ns: Any, store_id: str, path: str, before_ms: int | None, known: set[str], batch: int,
               with_files: bool) -> dict[str, Any]:
        self._ensure_date_form(ns)
        folder = self._folder(ns, store_id, path)
        items = folder.Items
        items.Sort("[ReceivedTime]", True)
        view = items
        if before_ms:
            # Minutes only: the minute after, then what is held is skipped.
            restricted = restrict(items, "ReceivedTime", "<=", before_ms + 60_000)
            if restricted is not None:
                restricted.Sort("[ReceivedTime]", True)
                view = restricted
        pool = int(view.Count)
        skipped = 0
        wanted: dict[str, Any] = {}
        for item in _walk_items(view):
            if int(attr(item, "Class", 0) or 0) != OL_MAIL_ITEM:
                skipped += 1
                continue
            entry_id = str(item.EntryID)
            if entry_id in known:
                skipped += 1
                continue
            if len(wanted) >= batch:
                break
            wanted[entry_id] = item
        messages = self._build(wanted, with_files)
        return {"folderId": str(attr(folder, "EntryID", "") or ""), "messages": messages,
                "remaining": max(0, pool - skipped - len(wanted))}

    def _one(self, ns: Any, store_id: str, entry_id: str, with_files: bool) -> dict[str, Any]:
        item = self._item(ns, store_id, entry_id)
        return self._build({entry_id: item}, with_files).get(entry_id) or {}

    def _attachment(self, ns: Any, store_id: str, entry_id: str, index: int) -> tuple[str, str, bytes]:
        item = self._item(ns, store_id, entry_id)
        html = "" if int(attr(item, "BodyFormat", 2) or 2) == OL_FORMAT_PLAIN else str(attr(item, "HTMLBody", "") or "")
        files = [entry for entry in classify(item, html) if not entry["inline"]]
        if not 0 <= index < len(files):
            raise OutlookError("That message has no attachment at that position any more.")
        entry = files[index]
        temp = self._temp()
        try:
            data = save_bytes(entry["att"], temp, entry["name"])
        finally:
            shutil.rmtree(temp, ignore_errors=True)
        if data is None:
            raise OutlookError("Outlook could not hand over that attachment.")
        return entry["name"], entry["mime"], data

    # Writing.

    def _flags(self, ns: Any, store_id: str, entry_id: str, seen: bool | None, flagged: bool | None) -> None:
        item = self._item(ns, store_id, entry_id)
        if seen is not None:
            item.UnRead = not seen
        if flagged is not None:
            item.FlagStatus = OL_FLAG_MARKED if flagged else 0
        item.Save()

    def _move(self, ns: Any, store_id: str, entry_id: str, destination: str) -> str:
        item = self._item(ns, store_id, entry_id)
        moved = item.Move(self._folder(ns, store_id, destination))
        return str(attr(moved, "EntryID", "") or "")

    def _delete(self, ns: Any, store_id: str, entry_id: str, permanent: bool) -> None:
        item = self._item(ns, store_id, entry_id)
        if permanent:
            store = self._store(ns, store_id)
            deleted = store.GetDefaultFolder(OL_FOLDER_DELETED)
            parent = attr(item, "Parent")
            if parent is None or str(attr(parent, "EntryID", "")) != str(deleted.EntryID):
                item = item.Move(deleted)
        item.Delete()

    def _create_folder(self, ns: Any, store_id: str, path: str) -> list[dict[str, Any]]:
        parent_path, _, name = path.rpartition("/")
        name = name.strip()
        if not name:
            raise OutlookError("A folder needs a name.")
        parent = self._folder(ns, store_id, parent_path) if parent_path else self._store(ns, store_id).GetRootFolder()
        parent.Folders.Add(name)
        return self._walk(ns, store_id)

    def _delete_folder(self, ns: Any, store_id: str, path: str) -> list[dict[str, Any]]:
        folder = self._folder(ns, store_id, path)
        protected = set(self._defaults(self._store(ns, store_id)).values())
        if str(attr(folder, "EntryID", "")) in protected:
            raise OutlookError(f"'{path}' is one of Outlook's own folders and cannot be deleted here.")
        folder.Delete()
        return self._walk(ns, store_id)

    def _send(self, ns: Any, store_id: str, mail: dict[str, Any]) -> dict[str, Any]:
        """Send one message. `mail`: to, cc, bcc, subject, html, text,
        attachments [{name, type, data, inline, cid}], replyTo and forwardOf
        (EntryIDs), inReplyTo and references (for a reply whose original is gone)."""
        self._store(ns, store_id)  # never from another mailbox when this one is gone
        original = None
        mode = "new"
        for key, kind in (("replyTo", "reply"), ("forwardOf", "forward")):
            if mail.get(key):
                with contextlib.suppress(OutlookError):
                    original = self._item(ns, store_id, str(mail[key]))
                    mode = kind
                    break
        if original is not None and mode == "reply":
            item = original.Reply()
        elif original is not None:
            item = original.Forward()
        else:
            item = self._app.CreateItem(0)
            account = self._account_for(ns, store_id)
            if account is not None:
                with contextlib.suppress(Exception):
                    item.SendUsingAccount = account
            if mail.get("inReplyTo"):
                with contextlib.suppress(Exception):
                    item.PropertyAccessor.SetProperty(PR_IN_REPLY_TO_ID, str(mail["inReplyTo"]))
            if mail.get("references"):
                with contextlib.suppress(Exception):
                    item.PropertyAccessor.SetProperty(PR_INTERNET_REFERENCES, str(mail["references"]))

        while int(item.Recipients.Count):
            item.Recipients.Remove(1)
        for key, kind in (("to", OL_TO), ("cc", OL_CC), ("bcc", OL_BCC)):
            for address in mail.get(key) or []:
                recipient = item.Recipients.Add(str(address))
                recipient.Type = kind
        item.Recipients.ResolveAll()
        if mail.get("subject") is not None:
            item.Subject = str(mail.get("subject") or "")

        html = str(mail.get("html") or "")
        text = str(mail.get("text") or "")
        # The page quotes the original itself: then what was written is the
        # whole body, and Outlook's own quote (and its images) would only repeat it.
        replace = mode != "new" and bool(html.strip()) and has_own_quote(html)
        if mode != "new":
            # Outlook copied the original's files; the person chose which go, and they come as uploads.
            existing = classify(item, str(attr(item, "HTMLBody", "") or ""))
            for entry in reversed(existing):
                if replace or not entry["inline"]:
                    item.Attachments.Remove(entry["position"])

        if mode == "new":
            if html.strip():
                item.HTMLBody = html
            else:
                item.Body = text
        elif replace:
            item.HTMLBody = html
        else:
            item.HTMLBody = _insert_top(str(attr(item, "HTMLBody", "") or ""), _fragment(html, text))

        temp = self._temp()
        try:
            for upload in mail.get("attachments") or []:
                path = temp / _safe_name(str(upload.get("name") or "attachment"))
                number = 2
                while path.exists():
                    path = temp / f"{number}-{_safe_name(str(upload.get('name') or 'attachment'))}"
                    number += 1
                path.write_bytes(bytes(upload.get("data") or b""))
                added = item.Attachments.Add(str(path), OL_BY_VALUE, 0, str(upload.get("name") or path.name))
                if upload.get("inline") and upload.get("cid"):
                    with contextlib.suppress(Exception):
                        added.PropertyAccessor.SetProperty(PR_ATTACH_CONTENT_ID, str(upload["cid"]))
                        added.PropertyAccessor.SetProperty(PR_ATTACHMENT_HIDDEN, True)
            item.Send()
        finally:
            shutil.rmtree(temp, ignore_errors=True)
        return {"ok": True, "mode": mode}

    def _account_for(self, ns: Any, store_id: str) -> Any:
        for account in each(attr(ns, "Accounts")):
            with contextlib.suppress(Exception):
                if str(account.DeliveryStore.StoreID) == store_id:
                    return account
        return None

    def _ensure_date_form(self, ns: Any) -> None:
        if DATE_FORM["checked"]:
            return
        try:
            form = probe_date_form(lambda: ns.GetDefaultFolder(OL_FOLDER_INBOX).Items)
        except Exception:  # noqa: BLE001  no Inbox to test on: keep the defaults
            return
        DATE_FORM.update(checked=True, form=form)

    def _check(self, ns: Any) -> dict[str, Any]:
        self._ensure_date_form(ns)
        stores = self._stores(ns)
        inbox = ns.GetDefaultFolder(OL_FOLDER_INBOX)
        items = inbox.Items
        items.Sort("[ReceivedTime]", True)
        newest: list[str] = []
        for item in _walk_items(items):
            if len(newest) >= 3:
                break
            if int(attr(item, "Class", 0) or 0) == OL_MAIL_ITEM:
                newest.append(_clean_header(attr(item, "Subject", "")) or "(no subject)")
        version = str(attr(self._app, "Version", "") or "")
        return {"version": version, "stores": stores, "inboxCount": int(items.Count), "newest": newest,
                "dateForm": DATE_FORM["form"]}

    # The public calls. Each runs on the COM thread and returns plain data.

    def status(self) -> dict[str, Any]:
        """{available, reason, stores: [{id, name, address}]}."""
        blocked = self._blocked()
        if blocked:
            return {"available": False, "reason": blocked, "stores": []}
        try:
            stores = self.run(self._stores)
        except OutlookError as exc:
            reason = exc.message if exc.message in (TIMED_OUT, NO_PYWIN32, NOT_INSTALLED) else NOT_REACHABLE
            return {"available": False, "reason": reason, "stores": []}
        return {"available": True, "reason": "", "stores": stores}

    def stores(self) -> list[dict[str, str]]:
        return self.run(self._stores)

    def folders(self, store_id: str) -> list[dict[str, Any]]:
        return self.run(self._walk, store_id)

    def read_folder(self, store_id: str, path: str, *, limit: int, since_ms: int | None = None,
                    known: set[str] | None = None, with_files: bool = True) -> dict[str, Any]:
        return self.run(self._read, store_id, path, int(limit), since_ms, set(known or ()), bool(with_files))

    def read_older(self, store_id: str, path: str, *, before_ms: int | None, known: set[str], batch: int,
                   with_files: bool = False) -> dict[str, Any]:
        return self.run(self._older, store_id, path, before_ms, set(known), int(batch), bool(with_files))

    def read_message(self, store_id: str, entry_id: str, *, with_files: bool = True) -> dict[str, Any]:
        return self.run(self._one, store_id, entry_id, bool(with_files))

    def fetch_attachment(self, store_id: str, entry_id: str, index: int) -> tuple[str, str, bytes]:
        return self.run(self._attachment, store_id, entry_id, int(index))

    def set_flags(self, store_id: str, entry_id: str, *, seen: bool | None = None, flagged: bool | None = None) -> None:
        self.run(self._flags, store_id, entry_id, seen, flagged)

    def move(self, store_id: str, entry_id: str, destination: str) -> str:
        return self.run(self._move, store_id, entry_id, destination)

    def delete(self, store_id: str, entry_id: str, *, permanent: bool = False) -> None:
        self.run(self._delete, store_id, entry_id, bool(permanent))

    def create_folder(self, store_id: str, path: str) -> list[dict[str, Any]]:
        return self.run(self._create_folder, store_id, path)

    def delete_folder(self, store_id: str, path: str) -> list[dict[str, Any]]:
        return self.run(self._delete_folder, store_id, path)

    def send(self, store_id: str, mail: dict[str, Any]) -> dict[str, Any]:
        return self.run(self._send, store_id, mail)

    def check(self) -> dict[str, Any]:
        return self.run(self._check)

    # The same, awaited, for code on the event loop.

    async def astatus(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.status)

    async def afolders(self, store_id: str) -> list[dict[str, Any]]:
        return await self.arun(self._walk, store_id)

    async def aread_folder(self, store_id: str, path: str, *, limit: int, since_ms: int | None = None,
                           known: set[str] | None = None, with_files: bool = True) -> dict[str, Any]:
        return await self.arun(self._read, store_id, path, int(limit), since_ms, set(known or ()), bool(with_files))

    async def asend(self, store_id: str, mail: dict[str, Any]) -> dict[str, Any]:
        return await self.arun(self._send, store_id, mail)

    def close(self) -> None:
        """Let go of Outlook and stop the thread."""
        with contextlib.suppress(Exception):
            self.thread.run(self._reset, timeout=10)
        self.thread.shutdown()


def _rest_is_empty(items: Any) -> bool:
    """Whether a walk stopped at a full window has no mail after it."""
    item = items.GetNext()
    while item is not None:
        if int(attr(item, "Class", 0) or 0) == OL_MAIL_ITEM:
            return False
        item = items.GetNext()
    return True


def _walk_items(items: Any) -> Iterator[Any]:
    item = items.GetFirst()
    while item is not None:
        yield item
        item = items.GetNext()


#: HRESULTs that mean Outlook went away (closed, restarted, RPC dropped).
_DISCONNECTED = {-2147417848, -2147023174, -2147023170, -2147221021, -2147417851}


def _looks_disconnected(exc: Exception) -> bool:
    code = getattr(exc, "hresult", None)
    if code is None and getattr(exc, "args", None):
        code = exc.args[0] if isinstance(exc.args[0], int) else None
    return code in _DISCONNECTED


def _explain(exc: Exception) -> str:
    """Outlook's own words, where it gave some."""
    detail = ""
    excepinfo = getattr(exc, "excepinfo", None)
    if excepinfo and len(excepinfo) > 2 and excepinfo[2]:
        detail = str(excepinfo[2])
    elif getattr(exc, "args", None):
        detail = str(exc.args[-1] if isinstance(exc.args[-1], str) else exc.args[0])
    detail = " ".join(detail.split())[:200]
    if _looks_disconnected(exc):
        return NOT_REACHABLE
    return f"Outlook refused that: {detail}" if detail else "Outlook refused that."


# ─────────────────────────────── The app's bridge ───────────────────────────────

_bridge: OutlookBridge | None = None
_bridge_lock = threading.Lock()


def default() -> OutlookBridge:
    """The bridge the app uses: real Outlook, or the stand-in with
    `ATHENA_LITE_FAKE_OUTLOOK=1`."""
    global _bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = OutlookBridge(_load_fake() if fake_requested() else None)
        return _bridge


def shutdown() -> None:
    """Close the app's bridge, if it was ever made. The app calls this on exit."""
    use(None)


def use(bridge: OutlookBridge | None) -> None:
    """Replace the app's bridge (tests), or forget it with None."""
    global _bridge
    with _bridge_lock:
        old, _bridge = _bridge, bridge
    if old is not None and old is not bridge:
        old.close()


# ─────────────────────────────── The check ───────────────────────────────


def check(bridge: OutlookBridge | None = None, out: Callable[[str], None] = print) -> int:
    """What `python -m src.outlookbridge check` prints. Reads only."""
    bridge = bridge or default()
    blocked = bridge._blocked()
    if blocked:
        out(blocked)
        return 1
    try:
        found = bridge.check()
    except OutlookError as exc:
        out(f"Classic Outlook is not reachable. {exc.message}")
        return 1
    out(f"Classic Outlook is reachable{' (version ' + found['version'] + ')' if found['version'] else ''}.")
    out("Mailboxes:")
    for store in found["stores"]:
        out(f"  {store['name']}  {store['address'] or '(no address)'}")
    out(f"Inbox: {found['inboxCount']} items")
    out("Newest in the Inbox:")
    for subject in found["newest"]:
        out(f"  {subject}")
    form = found.get("dateForm")
    if form:
        out(f"Date filter: works ({dt.datetime(2026, 11, 27, 14, 5).strftime(form)} style).")
    else:
        out("Date filter: not understood. Project Athena reads the newest mail instead, which is slower on big folders.")
    from src import outlookcalendar

    try:
        calendars = outlookcalendar.calendars(bridge)
        out(f"Calendars: {', '.join(c['path'] for c in calendars) or 'none'}")
        main_calendar = next((c for c in calendars if c["default"]), None)
        if main_calendar is not None:
            now = int(time.time() * 1000)
            coming = outlookcalendar.events(bridge, main_calendar["storeId"], main_calendar["id"], now, now + 7 * 86_400_000)
            out(f"Next 7 days in {main_calendar['name']}: {len(coming)} event{'' if len(coming) == 1 else 's'}")
    except OutlookError as exc:
        out(f"Calendar: not readable. {exc.message}")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] != ["check"]:
        print("Usage: python -m src.outlookbridge check")
        return 2
    try:
        return check()
    finally:
        with contextlib.suppress(Exception):
            default().close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
