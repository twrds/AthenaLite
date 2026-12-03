"""A small IMAP and SMTP server, in memory, for tests and for trying the Mail page.

    python tests/fake_mail_server.py --imap-port 1143 --smtp-port 1025

It prints the test login. In Settings, Mail, add the account with that
address and password, server 127.0.0.1, IMAP port 1143 and SMTP port 1025,
TLS off for both (plain connections are allowed to this computer only).

IMAP4rev1 over plain TCP: CAPABILITY (IMAP4rev1 IDLE UIDPLUS MOVE
SPECIAL-USE), LOGIN, LOGOUT, NOOP, LIST, LSUB, SELECT, EXAMINE, STATUS,
CREATE, DELETE, APPEND, CLOSE, EXPUNGE, IDLE/DONE, and UID SEARCH, UID FETCH
(FLAGS, UID, RFC822.SIZE, INTERNALDATE, RFC822, BODY[], BODY.PEEK[],
BODY.PEEK[HEADER], BODY.PEEK[TEXT]), UID STORE, UID COPY and UID MOVE.

SMTP: EHLO, HELO, AUTH PLAIN, AUTH LOGIN, MAIL FROM, RCPT TO, DATA, RSET,
NOOP, QUIT. Mail sent by the test address lands in its Sent folder (an APPEND
of the same Message-ID afterwards is not stored twice, as on many real
servers), and mail to the test address lands in its INBOX. A recipient at
`refused.example` is refused.

The mailbox starts with an INBOX of eight messages from invented senders
(plain text, an HTML newsletter with a remote image and a tracking pixel, an
invoice with a PDF and a CSV, a message with an inline image, a thread), and
Sent, Drafts, Trash, Archive and a folder with a non-ASCII name.

In tests:

    with FakeMailServer() as server:
        server.imap_port, server.smtp_port, server.store, server.smtp_messages
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import email.utils
import itertools
import re
import select
import socketserver
import struct
import threading
import time
import zlib
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from typing import Any

TEST_ADDRESS = "sara@nordvik.example"
TEST_PASSWORD = "test-password-1234"
TEST_NAME = "Sara Nordvik"
REFUSED_DOMAIN = "refused.example"
HOSTNAME = "mail.nordvik.example"

CANONICAL_FLAGS = {f.lower(): f for f in ("\\Seen", "\\Answered", "\\Flagged", "\\Deleted", "\\Draft", "\\Recent")}


def _flag(value: str) -> str:
    return CANONICAL_FLAGS.get(value.lower(), value)


def utf7_encode(name: str) -> str:
    """IMAP's modified UTF-7, for folder names."""
    out: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            encoded = base64.b64encode("".join(buffer).encode("utf-16-be")).decode("ascii")
            out.append("&" + encoded.rstrip("=").replace("/", ",") + "-")
            buffer.clear()

    for char in name:
        if char == "&":
            flush()
            out.append("&-")
        elif "\x20" <= char <= "\x7e":
            flush()
            out.append(char)
        else:
            buffer.append(char)
    flush()
    return "".join(out)


# The store.


@dataclass
class Message:
    uid: int
    raw: bytes
    flags: set[str] = field(default_factory=set)
    internal: float = field(default_factory=time.time)

    @property
    def message_id(self) -> str:
        return str(BytesHeaderParser().parsebytes(self.raw).get("Message-ID", "") or "").strip()

    def header_bytes(self) -> bytes:
        end = self.raw.find(b"\r\n\r\n")
        if end >= 0:
            return self.raw[: end + 4]
        end = self.raw.find(b"\n\n")
        return self.raw[: end + 2] if end >= 0 else self.raw

    def text_bytes(self) -> bytes:
        return self.raw[len(self.header_bytes()):]


@dataclass
class Folder:
    name: str
    attributes: list[str] = field(default_factory=list)
    uidvalidity: int = field(default_factory=lambda: int(time.time()) % 1_000_000 + 1)
    uidnext: int = 1
    messages: list[Message] = field(default_factory=list)


class Store:
    """Folders by their wire name, guarded by one lock."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.folders: dict[str, Folder] = {}
        self.version = 0

    def folder(self, name: str) -> Folder | None:
        if name.upper() == "INBOX":
            name = "INBOX"
        return self.folders.get(name)

    def create(self, name: str, attributes: list[str] | None = None) -> Folder:
        with self.lock:
            if name.upper() == "INBOX":
                name = "INBOX"
            folder = self.folders.get(name)
            if folder is None:
                folder = Folder(name=name, attributes=list(attributes or []))
                self.folders[name] = folder
                self.version += 1
            return folder

    def add(self, name: str, raw: bytes | EmailMessage, flags: Any = (), when: float | None = None) -> int:
        data = raw.as_bytes() if isinstance(raw, EmailMessage) else bytes(raw)
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        with self.lock:
            folder = self.folder(name) or self.create(name)
            uid = folder.uidnext
            folder.uidnext += 1
            folder.messages.append(Message(uid=uid, raw=data, flags={_flag(f) for f in flags}, internal=when or time.time()))
            self.version += 1
            return uid

    def find(self, name: str, message_id: str) -> Message | None:
        folder = self.folder(name)
        if folder is None or not message_id:
            return None
        return next((m for m in folder.messages if m.message_id == message_id), None)

    def subjects(self, name: str) -> list[str]:
        folder = self.folder(name)
        if folder is None:
            return []
        return [str(BytesHeaderParser().parsebytes(m.raw).get("Subject", "")) for m in folder.messages]


# Parsing IMAP commands.

_LITERAL = re.compile(rb"\{(\d+)(\+?)\}\r?\n?$")


def _tokens(text: str, literals: list[bytes]) -> list[Any]:
    """Atoms (str), quoted strings (str), lists (list) and literals (bytes)."""
    out: list[Any] = []
    stack: list[list[Any]] = [out]
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == " ":
            i += 1
        elif ch == "(":
            new: list[Any] = []
            stack[-1].append(new)
            stack.append(new)
            i += 1
        elif ch == ")":
            if len(stack) > 1:
                stack.pop()
            i += 1
        elif ch == '"':
            i += 1
            value = []
            while i < len(text) and text[i] != '"':
                if text[i] == "\\" and i + 1 < len(text):
                    i += 1
                value.append(text[i])
                i += 1
            i += 1
            stack[-1].append("".join(value))
        elif ch == "\x00":
            end = text.index("\x00", i + 1)
            stack[-1].append(literals[int(text[i + 1:end])])
            i = end + 1
        else:
            start = i
            depth = 0
            while i < len(text):
                c = text[i]
                if c == "[":
                    depth += 1
                elif c == "]":
                    depth -= 1
                elif depth == 0 and c in " ()":
                    break
                i += 1
            stack[-1].append(text[start:i])
    return out


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _uid_set(spec: str, uids: list[int]) -> list[int]:
    biggest = max(uids) if uids else 0
    wanted: set[int] = set()
    for piece in str(spec).split(","):
        if ":" in piece:
            a, b = piece.split(":", 1)
            low = biggest if a == "*" else int(a)
            high = biggest if b == "*" else int(b)
            low, high = min(low, high), max(low, high)
            wanted.update(u for u in uids if low <= u <= high)
        elif piece == "*":
            if biggest:
                wanted.add(biggest)
        elif piece.isdigit():
            wanted.add(int(piece))
    return [u for u in uids if u in wanted]


def _internaldate(when: float) -> str:
    return dt.datetime.fromtimestamp(when, dt.UTC).strftime('"%d-%b-%Y %H:%M:%S +0000"')


class _ImapHandler(socketserver.StreamRequestHandler):
    timeout = 300

    def setup(self) -> None:
        super().setup()
        self.fake: FakeMailServer = self.server.fake  # type: ignore[attr-defined]
        self.store = self.fake.store
        self.authed = False
        self.selected: str | None = None
        self.readonly = True

    def caps(self) -> str:
        caps = ["IMAP4rev1", "UIDPLUS", "MOVE", "SPECIAL-USE", "AUTH=PLAIN"]
        if self.fake.idle:
            caps.insert(1, "IDLE")
        return " ".join(caps)

    def send(self, line: str | bytes) -> None:
        data = line if isinstance(line, bytes) else line.encode("utf-8")
        self.wfile.write(data + b"\r\n")
        self.wfile.flush()

    def read_command(self) -> tuple[str, list[bytes]] | None:
        literals: list[bytes] = []
        parts: list[str] = []
        while True:
            line = self.rfile.readline(1_000_000)
            if not line:
                return None
            match = _LITERAL.search(line)
            if not match:
                parts.append(line.rstrip(b"\r\n").decode("utf-8", "replace"))
                return "".join(parts), literals
            parts.append(line[: match.start()].decode("utf-8", "replace") + f"\x00{len(literals)}\x00")
            if not match.group(2):
                self.send("+ Ready for literal data")
            literals.append(self.rfile.read(int(match.group(1))))

    def handle(self) -> None:
        self.send(f"* OK [CAPABILITY {self.caps()}] Fake IMAP ready")
        while not self.fake.stopping.is_set():
            try:
                got = self.read_command()
            except (OSError, ValueError):
                return
            if got is None:
                return
            text, literals = got
            tokens = _tokens(text, literals)
            if len(tokens) < 2 or not isinstance(tokens[0], str):
                self.send("* BAD Command not understood")
                continue
            tag, command, args = tokens[0], str(tokens[1]).upper(), tokens[2:]
            if command == "UID" and args:
                command, args = "UID " + str(args[0]).upper(), args[1:]
            try:
                if self.dispatch(tag, command, args) == "close":
                    return
            except (OSError, BrokenPipeError):
                return
            except Exception as exc:  # noqa: BLE001  a fake server answers BAD, never dies
                self.send(f"{tag} BAD {type(exc).__name__}")

    def dispatch(self, tag: str, command: str, args: list[Any]) -> str | None:
        if command == "CAPABILITY":
            self.send(f"* CAPABILITY {self.caps()}")
            return self.ok(tag, "CAPABILITY completed")
        if command == "NOOP":
            return self.ok(tag, "NOOP completed")
        if command == "LOGOUT":
            self.send("* BYE Logging out")
            self.ok(tag, "LOGOUT completed")
            return "close"
        if command == "LOGIN":
            user, password = (str(args[0]), str(args[1])) if len(args) >= 2 else ("", "")
            if user.lower() == self.fake.address.lower() and password == self.fake.password:
                self.authed = True
                self.fake.logins += 1
                return self.ok(tag, f"[CAPABILITY {self.caps()}] Logged in")
            self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
            return None
        if not self.authed:
            self.send(f"{tag} NO Log in first")
            return None
        handler = getattr(self, "cmd_" + command.replace(" ", "_").lower(), None)
        if handler is None:
            self.send(f"{tag} BAD Unknown command {command}")
            return None
        return handler(tag, args)

    def ok(self, tag: str, text: str = "completed") -> None:
        self.send(f"{tag} OK {text}")

    def no(self, tag: str, text: str) -> None:
        self.send(f"{tag} NO {text}")

    # Mailboxes.

    def _list(self, tag: str, args: list[Any], word: str) -> None:
        pattern = str(args[1]) if len(args) > 1 else "*"
        with self.store.lock:
            for folder in self.store.folders.values():
                if pattern not in ("*", "%") and folder.name != pattern:
                    continue
                attributes = " ".join(["\\HasNoChildren", *folder.attributes])
                self.send(f"* {word} ({attributes}) \"/\" {_quote(folder.name)}")
        self.ok(tag, f"{word} completed")

    def cmd_list(self, tag: str, args: list[Any]) -> None:
        self._list(tag, args, "LIST")

    def cmd_lsub(self, tag: str, args: list[Any]) -> None:
        self._list(tag, args, "LSUB")

    def _select(self, tag: str, args: list[Any], readonly: bool) -> None:
        name = str(args[0]) if args else ""
        with self.store.lock:
            folder = self.store.folder(name)
            if folder is None:
                self.selected = None
                return self.no(tag, "[NONEXISTENT] No such mailbox")
            self.selected, self.readonly = folder.name, readonly
            self.send("* FLAGS (\\Answered \\Flagged \\Deleted \\Seen \\Draft)")
            self.send(f"* {len(folder.messages)} EXISTS")
            self.send("* 0 RECENT")
            self.send(f"* OK [UIDVALIDITY {folder.uidvalidity}] UIDs valid")
            self.send(f"* OK [UIDNEXT {folder.uidnext}] Predicted next UID")
        self.ok(tag, f"[{'READ-ONLY' if readonly else 'READ-WRITE'}] {'EXAMINE' if readonly else 'SELECT'} completed")

    def cmd_select(self, tag: str, args: list[Any]) -> None:
        self._select(tag, args, False)

    def cmd_examine(self, tag: str, args: list[Any]) -> None:
        self._select(tag, args, True)

    def cmd_status(self, tag: str, args: list[Any]) -> None:
        name = str(args[0]) if args else ""
        items = args[1] if len(args) > 1 and isinstance(args[1], list) else []
        with self.store.lock:
            folder = self.store.folder(name)
            if folder is None:
                return self.no(tag, "[NONEXISTENT] No such mailbox")
            values = {
                "MESSAGES": len(folder.messages), "RECENT": 0, "UIDNEXT": folder.uidnext,
                "UIDVALIDITY": folder.uidvalidity, "UNSEEN": sum(1 for m in folder.messages if "\\Seen" not in m.flags),
            }
            shown = " ".join(f"{str(i).upper()} {values[str(i).upper()]}" for i in items if str(i).upper() in values)
            self.send(f"* STATUS {_quote(folder.name)} ({shown})")
        self.ok(tag, "STATUS completed")

    def cmd_create(self, tag: str, args: list[Any]) -> None:
        name = str(args[0]).rstrip("/") if args else ""
        if not name:
            return self.no(tag, "A name is needed")
        with self.store.lock:
            if self.store.folder(name) is not None:
                return self.no(tag, "[ALREADYEXISTS] Mailbox exists")
            self.store.create(name)
        self.ok(tag, "CREATE completed")

    def cmd_delete(self, tag: str, args: list[Any]) -> None:
        name = str(args[0]) if args else ""
        with self.store.lock:
            if name.upper() == "INBOX":
                return self.no(tag, "INBOX cannot be deleted")
            if self.store.folder(name) is None:
                return self.no(tag, "[NONEXISTENT] No such mailbox")
            del self.store.folders[name]
            self.store.version += 1
            if self.selected == name:
                self.selected = None
        self.ok(tag, "DELETE completed")

    def cmd_append(self, tag: str, args: list[Any]) -> None:
        name = str(args[0]) if args else ""
        flags: list[str] = []
        raw = b""
        for item in args[1:]:
            if isinstance(item, list):
                flags = [str(f) for f in item]
            elif isinstance(item, bytes):
                raw = item
        with self.store.lock:
            folder = self.store.folder(name)
            if folder is None:
                return self.no(tag, "[TRYCREATE] No such mailbox")
            held = self.store.find(folder.name, Message(0, raw).message_id)
            uid = held.uid if held is not None else self.store.add(folder.name, raw, flags)
            self.ok(tag, f"[APPENDUID {folder.uidvalidity} {uid}] APPEND completed")

    def _folder(self) -> Folder | None:
        return self.store.folder(self.selected) if self.selected else None

    def _expunge(self, folder: Folder, uids: set[int] | None = None) -> None:
        doomed = [i for i, m in enumerate(folder.messages) if "\\Deleted" in m.flags and (uids is None or m.uid in uids)]
        for index in reversed(doomed):
            del folder.messages[index]
            self.send(f"* {index + 1} EXPUNGE")
        if doomed:
            self.store.version += 1

    def cmd_expunge(self, tag: str, args: list[Any]) -> None:
        with self.store.lock:
            folder = self._folder()
            if folder is None:
                return self.no(tag, "Select a mailbox first")
            if self.readonly:
                return self.no(tag, "The mailbox is read-only")
            self._expunge(folder)
        self.ok(tag, "EXPUNGE completed")

    def cmd_close(self, tag: str, args: list[Any]) -> None:
        with self.store.lock:
            folder = self._folder()
            if folder is not None and not self.readonly:
                folder.messages = [m for m in folder.messages if "\\Deleted" not in m.flags]
                self.store.version += 1
            self.selected = None
        self.ok(tag, "CLOSE completed")

    def cmd_check(self, tag: str, args: list[Any]) -> None:
        self.ok(tag, "CHECK completed")

    # Messages, by UID.

    def cmd_uid_search(self, tag: str, args: list[Any]) -> None:
        with self.store.lock:
            folder = self._folder()
            if folder is None:
                return self.no(tag, "Select a mailbox first")
            found = list(folder.messages)
            words = [str(a).upper() if isinstance(a, str) else a for a in args]
            i = 0
            while i < len(words):
                word = words[i]
                if word == "CHARSET":
                    i += 2
                    continue
                if word == "UID" and i + 1 < len(words):
                    keep = set(_uid_set(str(args[i + 1]), [m.uid for m in folder.messages]))
                    found = [m for m in found if m.uid in keep]
                    i += 2
                    continue
                checks = {"SEEN": lambda m: "\\Seen" in m.flags, "UNSEEN": lambda m: "\\Seen" not in m.flags,
                          "FLAGGED": lambda m: "\\Flagged" in m.flags, "UNFLAGGED": lambda m: "\\Flagged" not in m.flags,
                          "DELETED": lambda m: "\\Deleted" in m.flags, "UNDELETED": lambda m: "\\Deleted" not in m.flags,
                          "ANSWERED": lambda m: "\\Answered" in m.flags}
                if word in checks:
                    found = [m for m in found if checks[word](m)]
                elif isinstance(word, str) and re.fullmatch(r"[\d:*,]+", word):
                    seqs = _uid_set(word, list(range(1, len(folder.messages) + 1)))
                    keep_ids = {folder.messages[s - 1].uid for s in seqs}
                    found = [m for m in found if m.uid in keep_ids]
                i += 1
            self.send("* SEARCH" + "".join(f" {m.uid}" for m in found))
        self.ok(tag, "SEARCH completed")

    def cmd_uid_fetch(self, tag: str, args: list[Any]) -> None:
        if len(args) < 2:
            return self.send(f"{tag} BAD FETCH needs a set and items")
        items = args[1] if isinstance(args[1], list) else [args[1]]
        names = [str(i).upper() for i in items]
        macros = {"FAST": ["FLAGS", "INTERNALDATE", "RFC822.SIZE"], "ALL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE"],
                  "FULL": ["FLAGS", "INTERNALDATE", "RFC822.SIZE"]}
        names = list(itertools.chain.from_iterable(macros.get(n, [n]) for n in names))
        with self.store.lock:
            folder = self._folder()
            if folder is None:
                return self.no(tag, "Select a mailbox first")
            wanted = set(_uid_set(str(args[0]), [m.uid for m in folder.messages]))
            for seq, message in enumerate(folder.messages, start=1):
                if message.uid not in wanted:
                    continue
                marks_seen = any(n in ("RFC822", "BODY[]", "BODY[TEXT]", "RFC822.TEXT") for n in names)
                if marks_seen and not self.readonly and "\\Seen" not in message.flags:
                    message.flags.add("\\Seen")
                    if "FLAGS" not in names:
                        names = ["FLAGS", *names]
                plain = [f"UID {message.uid}"]
                literals: list[tuple[str, bytes]] = []
                for name in names:
                    if name == "UID":
                        continue
                    if name == "FLAGS":
                        plain.insert(0, "FLAGS (" + " ".join(sorted(message.flags)) + ")")
                    elif name == "RFC822.SIZE":
                        plain.append(f"RFC822.SIZE {len(message.raw)}")
                    elif name == "INTERNALDATE":
                        plain.append(f"INTERNALDATE {_internaldate(message.internal)}")
                    elif name in ("RFC822", "BODY[]", "BODY.PEEK[]"):
                        literals.append(("RFC822" if name == "RFC822" else "BODY[]", message.raw))
                    elif name in ("BODY[HEADER]", "BODY.PEEK[HEADER]", "RFC822.HEADER"):
                        literals.append(("RFC822.HEADER" if name == "RFC822.HEADER" else "BODY[HEADER]", message.header_bytes()))
                    elif name in ("BODY[TEXT]", "BODY.PEEK[TEXT]", "RFC822.TEXT"):
                        literals.append(("RFC822.TEXT" if name == "RFC822.TEXT" else "BODY[TEXT]", message.text_bytes()))
                head = f"* {seq} FETCH (" + " ".join(plain)
                if not literals:
                    self.send(head + ")")
                    continue
                out = head.encode()
                for label, data in literals:
                    out += f" {label} {{{len(data)}}}\r\n".encode() + data
                self.wfile.write(out + b")\r\n")
                self.wfile.flush()
        self.ok(tag, "FETCH completed")

    def cmd_uid_store(self, tag: str, args: list[Any]) -> None:
        if len(args) < 3:
            return self.send(f"{tag} BAD STORE needs a set, an action and flags")
        action = str(args[1]).upper()
        flags = {_flag(str(f)) for f in (args[2] if isinstance(args[2], list) else [args[2]])}
        with self.store.lock:
            folder = self._folder()
            if folder is None:
                return self.no(tag, "Select a mailbox first")
            if self.readonly:
                return self.no(tag, "The mailbox is read-only")
            wanted = set(_uid_set(str(args[0]), [m.uid for m in folder.messages]))
            for seq, message in enumerate(folder.messages, start=1):
                if message.uid not in wanted:
                    continue
                if action.startswith("+"):
                    message.flags |= flags
                elif action.startswith("-"):
                    message.flags -= flags
                else:
                    message.flags = set(flags)
                if not action.endswith(".SILENT"):
                    self.send(f"* {seq} FETCH (UID {message.uid} FLAGS ({' '.join(sorted(message.flags))}))")
            self.store.version += 1
        self.ok(tag, "STORE completed")

    def _copy(self, tag: str, args: list[Any], *, move: bool) -> None:
        if len(args) < 2:
            return self.send(f"{tag} BAD A set and a mailbox are needed")
        with self.store.lock:
            folder = self._folder()
            if folder is None:
                return self.no(tag, "Select a mailbox first")
            target = self.store.folder(str(args[1]))
            if target is None:
                return self.no(tag, "[TRYCREATE] No such mailbox")
            if move and self.readonly:
                return self.no(tag, "The mailbox is read-only")
            wanted = set(_uid_set(str(args[0]), [m.uid for m in folder.messages]))
            old, new = [], []
            for message in [m for m in folder.messages if m.uid in wanted]:
                old.append(message.uid)
                new.append(self.store.add(target.name, message.raw, message.flags - {"\\Deleted"}, message.internal))
            code = f"[COPYUID {target.uidvalidity} {','.join(map(str, old))} {','.join(map(str, new))}]" if old else ""
            if move:
                if code:
                    self.send(f"* OK {code}")
                for message in folder.messages:
                    if message.uid in wanted:
                        message.flags.add("\\Deleted")
                self._expunge(folder, wanted)
        self.ok(tag, f"{code} {'MOVE' if move else 'COPY'} completed".strip())

    def cmd_uid_copy(self, tag: str, args: list[Any]) -> None:
        self._copy(tag, args, move=False)

    def cmd_uid_move(self, tag: str, args: list[Any]) -> None:
        self._copy(tag, args, move=True)

    def cmd_idle(self, tag: str, args: list[Any]) -> None:
        if not self.fake.idle:
            return self.send(f"{tag} BAD IDLE is not offered")
        folder = self._folder()
        count = len(folder.messages) if folder else 0
        self.send("+ idling")
        sock = self.request
        while not self.fake.stopping.is_set():
            readable, _, _ = select.select([sock], [], [], 0.1)
            if readable:
                line = self.rfile.readline()
                if not line or line.strip().upper() == b"DONE":
                    break
            folder = self._folder()
            now = len(folder.messages) if folder else 0
            if now != count:
                count = now
                self.send(f"* {now} EXISTS")
        self.ok(tag, "IDLE terminated")


# SMTP.


class _SmtpHandler(socketserver.StreamRequestHandler):
    timeout = 120

    def send(self, line: str) -> None:
        self.wfile.write(line.encode("utf-8") + b"\r\n")
        self.wfile.flush()

    def readline(self) -> str:
        return self.rfile.readline(100_000).decode("utf-8", "replace").rstrip("\r\n")

    def handle(self) -> None:
        fake: FakeMailServer = self.server.fake  # type: ignore[attr-defined]
        authed = False
        sender = ""
        recipients: list[str] = []
        self.send(f"220 {HOSTNAME} ESMTP fake ready")
        while not fake.stopping.is_set():
            try:
                line = self.readline()
            except OSError:
                return
            if not line and self.rfile.closed:
                return
            verb, _, rest = line.partition(" ")
            verb = verb.upper()
            if verb == "EHLO":
                for text in (f"250-{HOSTNAME}", "250-AUTH PLAIN LOGIN", "250-8BITMIME", "250-SIZE 52428800", "250 HELP"):
                    self.send(text)
            elif verb == "HELO":
                self.send(f"250 {HOSTNAME}")
            elif verb == "AUTH":
                mech, _, initial = rest.partition(" ")
                user = password = ""
                try:
                    if mech.upper() == "PLAIN":
                        if not initial:
                            self.send("334 ")
                            initial = self.readline()
                        _, user, password = base64.b64decode(initial).decode("utf-8").split("\x00", 2)
                    elif mech.upper() == "LOGIN":
                        if not initial:
                            self.send("334 " + base64.b64encode(b"Username:").decode())
                            initial = self.readline()
                        user = base64.b64decode(initial).decode("utf-8")
                        self.send("334 " + base64.b64encode(b"Password:").decode())
                        password = base64.b64decode(self.readline()).decode("utf-8")
                    else:
                        self.send("504 Unknown mechanism")
                        continue
                except (ValueError, UnicodeDecodeError):
                    self.send("501 Could not read that")
                    continue
                if user.lower() == fake.address.lower() and password == fake.password:
                    authed = True
                    self.send("235 Authentication succeeded")
                else:
                    self.send("535 Authentication failed")
            elif verb == "MAIL":
                if fake.require_auth and not authed:
                    self.send("530 Authentication required")
                    continue
                match = re.search(r"<([^>]*)>", rest)
                sender, recipients = (match.group(1) if match else ""), []
                self.send("250 OK")
            elif verb == "RCPT":
                match = re.search(r"<([^>]*)>", rest)
                address = match.group(1) if match else ""
                if address.lower().endswith("@" + REFUSED_DOMAIN):
                    self.send("550 No such user here")
                    continue
                recipients.append(address)
                self.send("250 OK")
            elif verb == "DATA":
                if not recipients:
                    self.send("503 No recipients")
                    continue
                self.send("354 End data with <CR><LF>.<CR><LF>")
                lines: list[bytes] = []
                while True:
                    raw = self.rfile.readline(1_000_000)
                    if not raw or raw in (b".\r\n", b".\n"):
                        break
                    lines.append(raw[1:] if raw.startswith(b"..") else raw)
                data = b"".join(lines)
                fake.received(sender, list(recipients), data)
                sender, recipients = "", []
                self.send("250 OK queued")
            elif verb in ("RSET", "NOOP"):
                if verb == "RSET":
                    sender, recipients = "", []
                self.send("250 OK")
            elif verb == "QUIT":
                self.send("221 Bye")
                return
            elif not line:
                return
            else:
                self.send("502 Command not implemented")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler: type, fake: FakeMailServer) -> None:
        self.fake = fake
        super().__init__(address, handler)


class FakeMailServer:
    """An IMAP and an SMTP server on 127.0.0.1, sharing one in-memory mailbox."""

    def __init__(self, *, host: str = "127.0.0.1", imap_port: int = 0, smtp_port: int = 0, address: str = TEST_ADDRESS,
                 password: str = TEST_PASSWORD, seed: bool = True, idle: bool = True, require_auth: bool = True) -> None:
        self.host, self.address, self.password = host, address, password
        self.idle, self.require_auth = idle, require_auth
        self.store = Store()
        self.smtp_messages: list[dict[str, Any]] = []
        self.logins = 0
        self.stopping = threading.Event()
        self._ports = (imap_port, smtp_port)
        self._servers: list[_Server] = []
        self._threads: list[threading.Thread] = []
        if seed:
            seed_mailbox(self.store, address)

    @property
    def imap_port(self) -> int:
        return self._servers[0].server_address[1]

    @property
    def smtp_port(self) -> int:
        return self._servers[1].server_address[1]

    def start(self) -> FakeMailServer:
        self.stopping.clear()
        for port, handler in zip(self._ports, (_ImapHandler, _SmtpHandler), strict=True):
            server = _Server((self.host, port), handler, self)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            thread.start()
            self._servers.append(server)
            self._threads.append(thread)
        return self

    def stop(self) -> None:
        self.stopping.set()
        for server in self._servers:
            server.shutdown()
            server.server_close()
        self._servers, self._threads = [], []

    def __enter__(self) -> FakeMailServer:
        return self.start()

    def __exit__(self, *_: Any) -> None:
        self.stop()

    def deliver(self, message: bytes | EmailMessage, folder: str = "INBOX", flags: Any = ()) -> int:
        """Put a message in a folder, as if it had just arrived."""
        return self.store.add(folder, message, flags)

    def received(self, sender: str, recipients: list[str], data: bytes) -> None:
        self.smtp_messages.append({"from": sender, "to": recipients, "data": data})
        if sender.lower() == self.address.lower():
            sent = sent_folder(self.store)
            if sent:
                self.store.add(sent, data, ["\\Seen"])
        if any(r.lower() == self.address.lower() for r in recipients):
            self.store.add("INBOX", data)


def sent_folder(store: Store) -> str | None:
    return next((f.name for f in store.folders.values() if "\\Sent" in f.attributes), None)


# The seeded mailbox.


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def _pdf(lines: list[str]) -> bytes:
    """A one-page PDF whose text a PDF reader can extract."""
    text = " ".join(f"({line}) Tj 0 -18 Td" for line in lines)
    stream = f"BT /F1 12 Tf 72 720 Td {text} ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def _message(sender: str, to: str, subject: str, hours_ago: float, *, text: str = "", html: str = "",
             message_id: str = "", in_reply_to: str = "", references: str = "") -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = email.utils.format_datetime(dt.datetime.now(dt.UTC) - dt.timedelta(hours=hours_ago))
    message["Message-ID"] = message_id or email.utils.make_msgid(domain=sender.rsplit("@", 1)[-1].rstrip(">"))
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = references
    message.set_content(text or "")
    if html:
        message.add_alternative(html, subtype="html")
    return message


def seed_mailbox(store: Store, address: str = TEST_ADDRESS) -> None:
    me = f"{TEST_NAME} <{address}>"
    for name, attributes in (("INBOX", []), ("Sent", ["\\Sent"]), ("Drafts", ["\\Drafts"]), ("Trash", ["\\Trash"]),
                             ("Archive", ["\\Archive"]), (utf7_encode("Kvitton & fakturor ö"), [])):
        store.create(name, attributes)
    now = time.time()

    def add(folder: str, message: EmailMessage, flags: Any, hours: float) -> None:
        store.add(folder, message, flags, now - hours * 3600)

    lena = "Lena Brandt <lena@harbor-logistics.example>"
    original = "<delivery-1@harbor-logistics.example>"
    reply = "<reply-1@nordvik.example>"

    add("INBOX", _message(lena, me, "Delivery window for Thursday", 50, message_id=original, text=(
        "Hi Sara,\n\nThe truck can reach you on Thursday between 7 and 9, or after 14.\n"
        "Which suits the bakery better?\n\nBest,\nLena\nHarbor Logistics")), ["\\Seen", "\\Answered"], 50)
    add("Sent", _message(me, lena, "Re: Delivery window for Thursday", 47, message_id=reply, in_reply_to=original,
                         references=original, text="Hi Lena,\n\nBetween 7 and 9 is perfect. The side door will be open.\n\nSara"),
        ["\\Seen"], 47)
    add("INBOX", _message(lena, me, "Re: Delivery window for Thursday", 3, in_reply_to=reply, references=f"{original} {reply}",
                          text="Great, 7 to 9 it is. The driver is called Ove and will ring when he is ten minutes out.\n\nLena"),
        [], 3)

    add("INBOX", _message("Maja Lind <maja@lindqvist-co.example>", me, "Fika på fredag?", 1, text=(
        "Hej Sara!\n\nShall we take fika on Friday at the café by the harbor? Around 15?\n\nMaja")), [], 1)

    invoice = _message("Nordlicht Print <accounts@nordlicht-print.example>", me, "Invoice 2026-114", 5, text=(
        "Hello,\n\nPlease find invoice 2026-114 for the November flyers attached, with the item list as CSV.\n"
        "Payment is due within 30 days.\n\nNordlicht Print, accounts"))
    invoice.add_attachment(_pdf(["Nordlicht Print", "Invoice 2026-114", "500 flyers, A5, two sides", "Total due: 1,240.00 EUR"]),
                           maintype="application", subtype="pdf", filename="invoice-2026-114.pdf")
    invoice.add_attachment(b"item,quantity,unit_price\nFlyer A5 two sides,500,2.20\nDesign proof,1,140.00\n",
                           maintype="text", subtype="csv", filename="items.csv")
    add("INBOX", invoice, [], 5)

    add("INBOX", _message("Fjord Coffee <news@fjordcoffee.example>", me, "Your November roasts are here", 9, text=(
        "November roasts: a washed Ethiopian and a dark Brazilian blend. Shop at https://fjordcoffee.example/shop"),
        html=(
            "<html><head><style>body{background:url(https://news.fjordcoffee.example/bg.png)}</style>"
            "<script>document.location='https://fjordcoffee.example/steal'</script></head><body>"
            "<table width='600' bgcolor='#f4efe6'><tr><td>"
            "<img src='https://news.fjordcoffee.example/img/november-hero.jpg' width='600' height='300' alt='Coffee beans'>"
            "<h1 style='color:#3b2a1a;position:fixed'>November roasts</h1>"
            "<p onclick=\"alert('hi')\">A washed Ethiopian with notes of apricot, and a dark Brazilian blend.</p>"
            "<p><a href='https://fjordcoffee.example/shop?utm_source=mail'>Shop the roasts</a> or "
            "<a href=\"javascript:alert('x')\">this link that does nothing</a>.</p>"
            "<form action='https://fjordcoffee.example/subscribe'><input name='email'><button>Join</button></form>"
            "<img src='https://news.fjordcoffee.example/open/7f3a9c.gif' width='1' height='1' alt=''>"
            "</td></tr></table></body></html>")), ["\\Seen"], 9)

    logo = _message("Tomas Ek <tomas@birchwood-studio.example>", me, "New logo proofs", 26, text=(
        "Hi Sara,\n\nHere is the first proof of the new logo. Tell me what you think.\n\nTomas"))
    logo.add_alternative("<p>Hi Sara,</p><p>Here is the first proof of the new logo:</p>"
                         "<p><img src='cid:logo-proof@birchwood-studio.example' width='96' height='96' alt='Logo proof'></p>"
                         "<p>Tell me what you think.</p><p>Tomas</p>", subtype="html")
    logo.get_payload()[1].add_related(_png(48, 48, (196, 120, 60)), maintype="image", subtype="png",
                                      cid="<logo-proof@birchwood-studio.example>", filename="logo-proof.png", disposition="inline")
    add("INBOX", logo, ["\\Flagged"], 26)

    add("INBOX", _message("Ida Holm <ida@nordvik.example>", me, "Minutes from Tuesday's planning meeting", 72, text=(
        "Minutes, planning meeting\n\n1. Christmas menu: three new pastries, tasting on the 5th.\n"
        "2. Opening hours: Saturdays from 8 in December.\n3. Supplier review: Sara to compare two flour mills.\n\nIda")),
        ["\\Seen"], 72)
    add("INBOX", _message("Swift Parcel <no-reply@swiftparcel.example>", me, "Your parcel is on its way", 96,
                          text="Your parcel 4471-0932 is on its way and arrives tomorrow between 10 and 14.",
                          html="<p>Your parcel <b>4471-0932</b> is on its way and arrives <b>tomorrow</b> between 10 and 14.</p>"),
        ["\\Seen"], 96)

    add("Sent", _message(me, "Erik Sand <erik@sandgrain-bakery.example>", "Quote request: 40 rye loaves weekly", 120,
                         text="Hi Erik,\n\nCould you quote 40 rye loaves a week from January, delivered on Mondays?\n\nSara"), ["\\Seen"], 120)
    add("Drafts", _message(me, "Ida Holm <ida@nordvik.example>", "Notes for the supplier review", 30,
                           text="Mill A: cheaper, slower delivery.\nMill B: organic, ships twice a week."), ["\\Seen", "\\Draft"], 30)
    add("Trash", _message("Greenleaf Garden <shop@greenleaf-garden.example>", me, "Weekend sale: 30% off planters", 200,
                          text="This weekend only: 30% off every planter."), ["\\Seen"], 200)
    add("Archive", _message("Noor Haddad <noor@haddad-legal.example>", me, "Contract signed", 480,
                            text="Hi Sara,\n\nBoth parties have signed. A copy is in the shared folder.\n\nNoor"), ["\\Seen"], 480)
    add("Archive", _message("Ida Holm <ida@nordvik.example>", me, "Welcome to the shared drive", 960,
                            text="The shared drive is set up. Recipes go in Kitchen, invoices in Office."), ["\\Seen"], 960)
    add(utf7_encode("Kvitton & fakturor ö"), _message("Kafé Hamnen <kvitto@kafe-hamnen.example>", me, "Kvitto 2291", 300,
                                                     text="Tack för ditt köp! 2 kaffe, 2 kanelbullar: 128 kr."), ["\\Seen"], 300)


def main() -> None:
    parser = argparse.ArgumentParser(description="A fake IMAP and SMTP server for trying Project Athena's Mail.")
    parser.add_argument("--imap-port", type=int, default=1143)
    parser.add_argument("--smtp-port", type=int, default=1025)
    parser.add_argument("--no-idle", action="store_true", help="do not offer IMAP IDLE")
    args = parser.parse_args()
    server = FakeMailServer(imap_port=args.imap_port, smtp_port=args.smtp_port, idle=not args.no_idle).start()
    print(f"Fake IMAP on 127.0.0.1:{server.imap_port}, SMTP on 127.0.0.1:{server.smtp_port} (no TLS)")
    print(f"Address:  {TEST_ADDRESS}")
    print(f"Password: {TEST_PASSWORD}")
    print("Ctrl+C stops it. Mail lives in memory only.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
