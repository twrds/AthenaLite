"""A stand-in for classic Outlook's object model, in memory.

`src/outlookbridge.py` talks to Outlook through COM: `Application`,
`GetNamespace("MAPI")`, stores, folders, `Items`, `MailItem` and so on. This
file has the same attribute and method names, so the bridge runs against it
unchanged on any computer. Tests pass `Application` as the bridge's
`application_factory`; `ATHENA_LITE_FAKE_OUTLOOK=1` makes the app itself use it,
to try "Outlook on this PC" on a Mac.

The mailbox is a made-up work mailbox at `contoso.example`: Morgan Lee's
Exchange store with an Inbox (and a Projects subfolder), Sent Items, Drafts,
Deleted Items, Archive and the folders Outlook keeps that hold no mail, plus
a small PST. Nothing here touches the network or the disk except
`Attachment.SaveAsFile`, which writes where it is told.

Behaviour worth knowing:

- Collections are 1-based (`Item(1)` is the first), as in COM.
- `Restrict` understands `[LastModificationTime]` and `[ReceivedTime]` with
  `>`, `>=`, `<`, `<=` and a date as `MM/DD/YYYY HH:MM AM` or `YYYY-MM-DD HH:MM`.
- `Move` gives the item a new EntryID, as Exchange does.
- `Send` files the item in Sent Items with a Message-ID and threading
  properties, and records it in `Mailbox.sent`.
- Calendars: `AppointmentItem` with meetings, attendees and recurring series
  (daily, weekly, monthly) with moved and deleted occurrences. As in Outlook,
  `Items.IncludeRecurrences = True` after `Sort("[Start]")` makes `Restrict`
  (which takes two conditions joined by `AND`) return each occurrence, and
  occurrences share their series' EntryID; `GetOccurrence` wants an
  occurrence's original start. Sent invites and cancellations are recorded in
  `Mailbox.invites`.
- `Mailbox.now()` is the clock (this computer's, in local time); tests move
  it on with `Mailbox.advance()`. The seeded mail has fixed dates in November 2026.
"""

from __future__ import annotations

import datetime as dt
import itertools
import re
from pathlib import Path
from typing import Any

# Item classes and folder kinds, as Outlook numbers them.
OL_MAIL = 43
OL_APPOINTMENT = 26
OL_MEETING = 53
MAIL_ITEM, APPOINTMENT_ITEM, CONTACT_ITEM, TASK_ITEM, JOURNAL_ITEM, NOTE_ITEM = 0, 1, 2, 3, 4, 5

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

#: A one-page PDF that says "Q4 budget: 1,240,000 USD".
PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
       b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
       b"4 0 obj<</Length 52>>stream\nBT /F1 12 Tf 10 50 Td (Q4 budget: 1,240,000 USD) Tj ET\nendstream endobj\n"
       b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n")
#: A 1x1 PNG.
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


class FakeComError(Exception):
    """What a refused COM call raises here."""


_ids = itertools.count(1)


def _entry_id() -> str:
    return f"00000000A1B2C3D4E5F60718293A4B5C6D7E8F90{next(_ids):024X}"


class Collection:
    """A COM collection: `Count`, 1-based `Item(i)`, and iteration."""

    def __init__(self, items: list[Any] | None = None) -> None:
        self._items = list(items or [])

    @property
    def Count(self) -> int:  # noqa: N802  COM names
        return len(self._items)

    def Item(self, index: Any) -> Any:  # noqa: N802
        if isinstance(index, str):
            for entry in self._items:
                if getattr(entry, "Name", None) == index or getattr(entry, "DisplayName", None) == index:
                    return entry
            raise FakeComError(f"No item named {index!r}.")
        if not 1 <= int(index) <= len(self._items):
            raise FakeComError("Array index out of bounds.")
        return self._items[int(index) - 1]

    def __iter__(self):
        return iter(list(self._items))

    def __len__(self) -> int:
        return len(self._items)


class PropertyAccessor:
    def __init__(self, props: dict[str, Any]) -> None:
        self._props = props

    def GetProperty(self, name: str) -> Any:  # noqa: N802
        if name not in self._props:
            raise FakeComError(f"The property {name!r} is unknown or cannot be found.")
        return self._props[name]

    def SetProperty(self, name: str, value: Any) -> None:  # noqa: N802
        self._props[name] = value


class ExchangeUser:
    def __init__(self, name: str, smtp: str) -> None:
        self.Name = name
        self.PrimarySmtpAddress = smtp


class AddressEntry:
    """A sender or recipient. Exchange people have an X500 `Address` and an
    SMTP address only through `GetExchangeUser()`."""

    def __init__(self, name: str, smtp: str, *, exchange: bool) -> None:
        self.Name = name
        self.Type = "EX" if exchange else "SMTP"
        self.Address = f"/o=ExchangeLabs/ou=Exchange Administrative Group/cn=Recipients/cn={name.replace(' ', '').lower()}" if exchange else smtp
        self._smtp = smtp

    def GetExchangeUser(self) -> ExchangeUser | None:  # noqa: N802
        return ExchangeUser(self.Name, self._smtp) if self.Type == "EX" else None


class Recipient:
    def __init__(self, mailbox: Mailbox, address: str, kind: int = 1) -> None:
        name, smtp = mailbox.person(address)
        self.Name = name
        self.Type = kind
        self.Resolved = False
        exchange = smtp.endswith("@contoso.example")
        self.AddressEntry = AddressEntry(name, smtp, exchange=exchange)
        self.Address = self.AddressEntry.Address
        self.PropertyAccessor = PropertyAccessor({PR_SMTP_ADDRESS: smtp})

    def Resolve(self) -> bool:  # noqa: N802
        self.Resolved = True
        return True


class Recipients(Collection):
    def __init__(self, mailbox: Mailbox) -> None:
        super().__init__()
        self._mailbox = mailbox

    def Add(self, address: str) -> Recipient:  # noqa: N802
        recipient = Recipient(self._mailbox, address)
        self._items.append(recipient)
        return recipient

    def Remove(self, index: int) -> None:  # noqa: N802
        del self._items[int(index) - 1]

    def ResolveAll(self) -> bool:  # noqa: N802
        for recipient in self._items:
            recipient.Resolve()
        return True


class Attachment:
    def __init__(self, name: str, data: bytes, *, mime: str = "", cid: str = "", kind: int = 1) -> None:
        self.FileName = name
        self.DisplayName = name
        self.Type = kind
        self._data = data
        props: dict[str, Any] = {}
        if mime:
            props[PR_ATTACH_MIME_TAG] = mime
        if cid:
            props[PR_ATTACH_CONTENT_ID] = cid
        self.PropertyAccessor = PropertyAccessor(props)

    @property
    def Size(self) -> int:  # noqa: N802
        return len(self._data) + 200

    def SaveAsFile(self, path: str) -> None:  # noqa: N802
        Path(path).write_bytes(self._data)

    def copy(self) -> Attachment:
        clone = Attachment(self.FileName, self._data)
        clone.PropertyAccessor = PropertyAccessor(dict(self.PropertyAccessor._props))
        return clone


class Attachments(Collection):
    def Add(self, source: str, kind: int = 1, position: int = 0, display_name: str = "") -> Attachment:  # noqa: N802
        path = Path(source)
        attachment = Attachment(display_name or path.name, path.read_bytes())
        attachment.FileName = path.name if not display_name else display_name
        self._items.append(attachment)
        return attachment

    def Remove(self, index: int) -> None:  # noqa: N802
        del self._items[int(index) - 1]


class Account:
    def __init__(self, name: str, smtp: str, store: Store) -> None:
        self.DisplayName = name
        self.UserName = name
        self.SmtpAddress = smtp
        self.DeliveryStore = store


class Item:
    """Anything a folder holds. Mail is `MailItem`; this base stands in for
    appointments and meeting requests, which the bridge must skip."""

    def __init__(self, mailbox: Mailbox, *, klass: int, subject: str = "") -> None:
        self._mailbox = mailbox
        self.Class = klass
        self.Subject = subject
        self.EntryID = ""
        self.Parent: Folder | None = None
        now = mailbox.now()
        self.ReceivedTime = now
        self.LastModificationTime = now
        self.UnRead = False
        self.FlagStatus = 0

    def Save(self) -> None:  # noqa: N802
        self.LastModificationTime = self._mailbox.now()
        self._mailbox.saves += 1


class MailItem(Item):
    def __init__(self, mailbox: Mailbox, *, subject: str = "", body: str = "", html: str = "", sender: str = "",
                 to: list[str] | None = None, cc: list[str] | None = None, received: dt.datetime | None = None,
                 unread: bool = False, flagged: bool = False, message_id: str = "", in_reply_to: str = "",
                 references: str = "", attachments: list[Attachment] | None = None, sent: bool = True) -> None:
        super().__init__(mailbox, klass=OL_MAIL, subject=subject)
        self._body = body
        self._html = ""
        self.BodyFormat = 1
        if html:
            self.HTMLBody = html
        self.Recipients = Recipients(mailbox)
        for address in to or []:
            self.Recipients.Add(address).Type = 1
        for address in cc or []:
            self.Recipients.Add(address).Type = 2
        self.Attachments = Attachments(attachments or [])
        self.Sent = sent
        self.UnRead = unread
        self.FlagStatus = 2 if flagged else 0
        self.SendUsingAccount: Account | None = None
        if received is not None:
            self.ReceivedTime = received
            self.LastModificationTime = received
        self.SentOn = self.ReceivedTime
        props: dict[str, Any] = {}
        if message_id:
            props[PR_INTERNET_MESSAGE_ID] = message_id
        if in_reply_to:
            props[PR_IN_REPLY_TO_ID] = in_reply_to
        if references:
            props[PR_INTERNET_REFERENCES] = references
        self.PropertyAccessor = PropertyAccessor(props)
        self._set_sender(sender or mailbox.owner_address)

    def _set_sender(self, address: str) -> None:
        name, smtp = self._mailbox.person(address)
        exchange = smtp.endswith("@contoso.example")
        self.SenderName = name
        self.Sender = AddressEntry(name, smtp, exchange=exchange)
        self.SenderEmailType = self.Sender.Type
        self.SenderEmailAddress = self.Sender.Address
        if exchange:
            self.PropertyAccessor._props.pop(PR_SENDER_SMTP_ADDRESS, None)
        else:
            self.PropertyAccessor._props[PR_SENDER_SMTP_ADDRESS] = smtp

    # As in Outlook: setting HTML makes the item HTML, and the text follows it.

    @property
    def HTMLBody(self) -> str:  # noqa: N802
        return self._html

    @HTMLBody.setter
    def HTMLBody(self, value: str) -> None:  # noqa: N802
        self._html = str(value or "")
        if self._html:
            self.BodyFormat = 2
            self._body = ""  # Outlook rebuilds the text from the new HTML

    @property
    def Body(self) -> str:  # noqa: N802
        if self._body or not self._html:
            return self._body
        text = re.sub(r"(?is)<(head|style|script)[^>]*>.*?</\1>", "", self._html)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
        return re.sub(r"<[^>]+>", "", text).strip()

    @Body.setter
    def Body(self, value: str) -> None:  # noqa: N802
        self._body = str(value or "")

    def _line(self, kind: int) -> str:
        return "; ".join(r.Name for r in self.Recipients if r.Type == kind)

    @property
    def To(self) -> str:  # noqa: N802
        return self._line(1)

    @property
    def CC(self) -> str:  # noqa: N802
        return self._line(2)

    @property
    def BCC(self) -> str:  # noqa: N802
        return self._line(3)

    @property
    def Size(self) -> int:  # noqa: N802
        return len(self.Body) + len(self.HTMLBody) + sum(a.Size for a in self.Attachments) + 400

    # Writing.

    def Move(self, folder: Folder) -> MailItem:  # noqa: N802
        if self.Parent is not None:
            self.Parent._remove(self)
        folder._add(self)
        self.EntryID = _entry_id()
        self.LastModificationTime = self._mailbox.now()
        return self

    def Delete(self) -> None:  # noqa: N802
        store = self.Parent.Store if self.Parent else self._mailbox.stores[0]
        deleted = store.GetDefaultFolder(3)
        if self.Parent is deleted or self.Parent is None:
            if self.Parent is not None:
                self.Parent._remove(self)
            self._mailbox.purged.append(self.Subject)
            return
        self.Move(deleted)

    def _respond(self, prefix: str, *, keep_files: bool) -> MailItem:
        when = self.ReceivedTime.strftime("%A, %B %d, %Y %I:%M %p")
        quoted = re.sub(r"(?is)^.*?<body[^>]*>|</body>.*$", "", self.HTMLBody) if self.HTMLBody else self.Body.replace("\n", "<br>")
        html = (f"<html><head><meta charset=\"utf-8\"></head><body><div id=\"divRplyFwdMsg\"><hr><b>From:</b> {self.SenderName}<br>"
                f"<b>Sent:</b> {when}<br><b>Subject:</b> {self.Subject}</div><div>{quoted}</div></body></html>")
        reply = MailItem(self._mailbox, subject=f"{prefix}: {self.Subject}", html=html, sent=False,
                         attachments=[a.copy() for a in self.Attachments] if keep_files else
                         [a.copy() for a in self.Attachments if PR_ATTACH_CONTENT_ID in a.PropertyAccessor._props])
        reply.Body = f"\n\nFrom: {self.SenderName}\nSubject: {self.Subject}\n\n{self.Body}"
        reply._original = self
        reply._verb = 104 if prefix == "FW" else 102
        return reply

    def Reply(self) -> MailItem:  # noqa: N802
        reply = self._respond("RE", keep_files=False)
        reply.Recipients.Add(self.Sender._smtp).Type = 1
        return reply

    def ReplyAll(self) -> MailItem:  # noqa: N802
        reply = self.Reply()
        own = self._mailbox.owner_address
        for recipient in self.Recipients:
            smtp = recipient.PropertyAccessor.GetProperty(PR_SMTP_ADDRESS)
            if smtp != own:
                reply.Recipients.Add(smtp).Type = 2 if recipient.Type == 2 else 1
        return reply

    def Forward(self) -> MailItem:  # noqa: N802
        return self._respond("FW", keep_files=True)

    def Send(self) -> None:  # noqa: N802
        if not self.Recipients.Count:
            raise FakeComError("Outlook does not recognize one or more names.")
        mailbox = self._mailbox
        account = self.SendUsingAccount or mailbox.accounts[0]
        store = account.DeliveryStore
        self._set_sender(account.SmtpAddress)
        message_id = f"<{next(_ids)}.sent@contoso.example>"
        self.PropertyAccessor.SetProperty(PR_INTERNET_MESSAGE_ID, message_id)
        original = getattr(self, "_original", None)
        if original is not None:
            origin_id = original.PropertyAccessor._props.get(PR_INTERNET_MESSAGE_ID, "")
            chain = " ".join(p for p in [original.PropertyAccessor._props.get(PR_INTERNET_REFERENCES, ""), origin_id] if p)
            if getattr(self, "_verb", 102) == 102 and origin_id:
                self.PropertyAccessor.SetProperty(PR_IN_REPLY_TO_ID, origin_id)
            if chain:
                self.PropertyAccessor.SetProperty(PR_INTERNET_REFERENCES, chain)
            original.PropertyAccessor.SetProperty(PR_LAST_VERB_EXECUTED, getattr(self, "_verb", 102))
            original.LastModificationTime = mailbox.now()
        self.Sent = True
        self.UnRead = False
        self.ReceivedTime = self.SentOn = self.LastModificationTime = mailbox.now()
        if self.Parent is not None:
            self.Parent._remove(self)
        store.GetDefaultFolder(5)._add(self)
        self.EntryID = _entry_id()
        mailbox.sent.append(self)

    def Close(self, save_mode: int = 1) -> None:  # noqa: N802
        return None


# Calendars.

OL_NON_MEETING, OL_MEETING_STATUS, OL_MEETING_RECEIVED, OL_MEETING_CANCELED, OL_MEETING_RECEIVED_CANCELED = 0, 1, 3, 5, 7
OL_RESPONSE_NONE, OL_RESPONSE_ORGANIZED, OL_RESPONSE_ACCEPTED = 0, 1, 3
OL_DAILY, OL_WEEKLY, OL_MONTHLY = 0, 1, 2
#: Outlook's day mask: Sunday 1, Monday 2, ... Saturday 64. Python's weekday() is Monday 0.
DAY_BITS = {0: 2, 1: 4, 2: 8, 3: 16, 4: 32, 5: 64, 6: 1}


class RecurrenceException:
    def __init__(self, original: dt.datetime, item: AppointmentItem | None) -> None:
        self.OriginalDate = original
        self.Deleted = item is None
        self._item = item

    @property
    def AppointmentItem(self) -> AppointmentItem:  # noqa: N802
        if self._item is None:
            raise FakeComError("The occurrence was deleted.")
        return self._item


class RecurrencePattern:
    """Daily, weekly (with a day mask) or monthly on a day, from the series'
    start, until `PatternEndDate` or for `Occurrences` times."""

    def __init__(self, master: AppointmentItem, *, kind: int = OL_WEEKLY, interval: int = 1, days: int = 0,
                 until: dt.date | None = None, count: int = 0) -> None:
        self._master = master
        self.RecurrenceType = kind
        self.Interval = interval
        self.DayOfWeekMask = days or DAY_BITS[master.Start.weekday()]
        self.PatternStartDate = master.Start.date()
        self.PatternEndDate = until or dt.date(4500, 8, 31)
        self.NoEndDate = until is None and not count
        self.Occurrences = count
        self._changed: dict[dt.datetime, AppointmentItem | None] = {}

    @property
    def Exceptions(self) -> Collection:  # noqa: N802
        return Collection([RecurrenceException(original, item) for original, item in sorted(self._changed.items())])

    def _starts(self, low: dt.datetime, high: dt.datetime) -> list[dt.datetime]:
        first = self._master.Start
        duration = self._master.End - self._master.Start
        out: list[dt.datetime] = []
        seen = 0
        day = first.date()
        while day <= self.PatternEndDate and day <= (high + dt.timedelta(days=1)).date():
            weeks = (day - first.date()).days // 7
            hit = False
            if self.RecurrenceType == OL_DAILY:
                hit = (day - first.date()).days % self.Interval == 0
            elif self.RecurrenceType == OL_WEEKLY:
                hit = weeks % self.Interval == 0 and bool(self.DayOfWeekMask & DAY_BITS[day.weekday()])
            elif self.RecurrenceType == OL_MONTHLY:
                months = (day.year - first.year) * 12 + day.month - first.month
                hit = day.day == first.day and months % self.Interval == 0
            if hit:
                seen += 1
                if self.Occurrences and seen > self.Occurrences:
                    break
                start = dt.datetime.combine(day, first.time())
                if start + duration > low and start < high:
                    out.append(start)
            day += dt.timedelta(days=1)
        return out

    def _occurrence(self, original: dt.datetime) -> AppointmentItem:
        master = self._master
        item = AppointmentItem.__new__(AppointmentItem)
        item.__dict__.update({k: v for k, v in master.__dict__.items() if k != "_pattern"})
        item.Recipients = master.Recipients
        item._pattern = None
        item._master = master
        item._original = original
        item.Start = original
        item.End = original + (master.End - master.Start)
        item.RecurrenceState = 2
        return item

    def _instances(self, low: dt.datetime, high: dt.datetime) -> list[AppointmentItem]:
        out = []
        for original in self._starts(low - dt.timedelta(days=60), high + dt.timedelta(days=60)):
            if original in self._changed:
                changed = self._changed[original]
                if changed is not None and changed.End > low and changed.Start < high:
                    out.append(changed)
                continue
            occurrence = self._occurrence(original)
            if occurrence.End > low and occurrence.Start < high:
                out.append(occurrence)
        return out

    def GetOccurrence(self, start: Any) -> AppointmentItem:  # noqa: N802
        when = dt.datetime(start.year, start.month, start.day, start.hour, start.minute)
        if when in self._changed:
            changed = self._changed[when]
            if changed is None:
                raise FakeComError("You changed one of the recurrences of this item, and this instance no longer exists.")
            return changed
        if when not in self._starts(when - dt.timedelta(minutes=1), when + dt.timedelta(minutes=1)):
            raise FakeComError("You changed one of the recurrences of this item, and this instance no longer exists.")
        return self._occurrence(when)


class AppointmentItem(Item):
    """An appointment or a meeting. `organizer` other than the mailbox owner
    makes it a meeting received; attendees and the owner as organizer make it
    one the owner sends."""

    def __init__(self, mailbox: Mailbox, *, subject: str = "", start: dt.datetime, end: dt.datetime, all_day: bool = False,
                 location: str = "", body: str = "", organizer: str = "", attendees: list[str] | None = None,
                 optional: list[str] | None = None, private: bool = False, busy: int = 2) -> None:
        super().__init__(mailbox, klass=OL_APPOINTMENT, subject=subject)
        self.Start, self.End = start, end
        self.AllDayEvent = all_day
        self.Location = location
        self.Body = body
        self.BusyStatus = busy
        self.Sensitivity = 2 if private else 0
        self.Categories = ""
        self.ReminderSet = True
        self.GlobalAppointmentID = f"040000008200E00074C5B7101A82E008{next(_ids):032X}"
        organizer = organizer or mailbox.owner_address
        name, smtp = mailbox.person(organizer)
        self._organizer = AddressEntry(name, smtp, exchange=smtp.endswith("@contoso.example"))
        self.Organizer = name
        self.Recipients = Recipients(mailbox)
        for address in attendees or []:
            self.Recipients.Add(address).Type = 1
        for address in optional or []:
            self.Recipients.Add(address).Type = 2
        mine = smtp == mailbox.owner_address
        meeting = bool(attendees or optional)
        self.MeetingStatus = OL_NON_MEETING if not meeting else (OL_MEETING_STATUS if mine else OL_MEETING_RECEIVED)
        self.ResponseStatus = OL_RESPONSE_NONE if not meeting else (OL_RESPONSE_ORGANIZED if mine else OL_RESPONSE_ACCEPTED)
        self.RecurrenceState = 0
        self._pattern: RecurrencePattern | None = None
        self._master: AppointmentItem | None = None
        self._original: dt.datetime | None = None
        self._home: Folder | None = None

    def repeat(self, **pattern: Any) -> AppointmentItem:
        """Seed helper: make this a recurring series."""
        self._pattern = RecurrencePattern(self, **pattern)
        self.RecurrenceState = 1
        return self

    @property
    def IsRecurring(self) -> bool:  # noqa: N802
        return self._pattern is not None or self._master is not None

    def GetRecurrencePattern(self) -> RecurrencePattern:  # noqa: N802
        if self._master is not None:
            return self._master.GetRecurrencePattern()
        if self._pattern is None:
            self._pattern = RecurrencePattern(self)
            self.RecurrenceState = 1
        return self._pattern

    def GetOrganizer(self) -> AddressEntry:  # noqa: N802
        return self._organizer

    def Save(self) -> None:  # noqa: N802
        super().Save()
        if self._master is not None:
            self.RecurrenceState = 3
            self._master._pattern._changed[self._original] = self
            return
        if self.Parent is None and self._home is not None:
            self._home._add(self)

    def Send(self) -> None:  # noqa: N802
        if self.MeetingStatus not in (OL_MEETING_STATUS, OL_MEETING_CANCELED):
            raise FakeComError("This item is not a meeting you organize, so it cannot be sent.")
        if not self.Recipients.Count:
            raise FakeComError("Outlook does not recognize one or more names.")
        self.Save()
        self._mailbox.invites.append((self.Subject, self.MeetingStatus,
                                      [r.PropertyAccessor.GetProperty(PR_SMTP_ADDRESS) for r in self.Recipients]))

    def Delete(self) -> None:  # noqa: N802
        if self._master is not None:
            self._master._pattern._changed[self._original] = None
            return
        if self.Parent is not None:
            self.Parent._remove(self)
        self._mailbox.purged.append(self.Subject)


class Items(Collection):
    """A view of a folder's items: `Sort` and `Restrict` give views, as in
    Outlook, and `GetFirst`/`GetNext` walk one."""

    def __init__(self, items: list[Any], log: list[str] | None = None, folder: Folder | None = None) -> None:
        super().__init__(items)
        self._cursor = 0
        self._log = log if log is not None else []
        self._folder = folder
        self._sort: tuple[str, bool] | None = None
        #: As in Outlook: set after `Sort("[Start]")`, it makes `Restrict` and a
        #: walk return each occurrence of a recurring series.
        self.IncludeRecurrences = False

    def Sort(self, prop: str, descending: bool = False) -> None:  # noqa: N802
        key = prop.strip("[]")
        self._sort = (key, bool(descending))
        self._items.sort(key=lambda item: getattr(item, key), reverse=bool(descending))

    def Add(self, kind: int = 1) -> Any:  # noqa: N802
        if kind != APPOINTMENT_ITEM or self._folder is None:
            raise FakeComError("Only appointments are added through Items here.")
        start = self._folder._mailbox.now().replace(minute=0, second=0) + dt.timedelta(hours=1)
        item = AppointmentItem(self._folder._mailbox, start=start, end=start + dt.timedelta(minutes=30))
        item._home = self._folder
        return item

    def _expanded(self, low: dt.datetime | None, high: dt.datetime | None) -> list[Any]:
        if not self.IncludeRecurrences or self._sort is None or self._sort[0] != "Start":
            return list(self._items)
        low = low or dt.datetime(1990, 1, 1)
        high = high or dt.datetime.now() + dt.timedelta(days=5 * 365)
        out: list[Any] = []
        for item in self._items:
            pattern = getattr(item, "_pattern", None)
            if pattern is None:
                out.append(item)
            else:
                out.extend(pattern._instances(low, high))
        out.sort(key=lambda item: item.Start, reverse=self._sort[1])
        return out

    def Restrict(self, query: str) -> Items:  # noqa: N802
        conditions = []
        for part in re.split(r"\s+AND\s+", query.strip(), flags=re.IGNORECASE):
            match = re.fullmatch(r"\s*\[(\w+)\]\s*(>=|<=|>|<)\s*'([^']+)'\s*", part)
            if match is None:
                raise FakeComError(f"Cannot parse condition {query!r}.")
            prop, op, raw = match.groups()
            conditions.append((prop, op, _parse_date(raw)))
        self._log.append(query)
        # The window a recurring series is opened over: `[Start] < high` and `[End] > low`.
        high = min((w for p, o, w in conditions if p == "Start" and o in ("<", "<=")), default=None)
        low = max((w for p, o, w in conditions if p == "End" and o in (">", ">=")), default=None)
        tests = {">": lambda a, w: a > w, ">=": lambda a, w: a >= w, "<": lambda a, w: a < w, "<=": lambda a, w: a <= w}
        kept = [item for item in self._expanded(low, high)
                if all(tests[op](getattr(item, prop).replace(second=0, microsecond=0), when) for prop, op, when in conditions)]
        view = Items(kept, self._log, self._folder)
        view._sort, view.IncludeRecurrences = self._sort, False
        return view

    @property
    def Count(self) -> int:  # noqa: N802
        # Outlook gives a meaningless number while recurrences are included.
        return 2147483647 if self.IncludeRecurrences else len(self._items)

    def GetFirst(self) -> Any:  # noqa: N802
        self._cursor = 0
        if self.IncludeRecurrences:
            self._items = self._expanded(None, None)
            self.IncludeRecurrences = False
        return self.GetNext()

    def GetNext(self) -> Any:  # noqa: N802
        if self._cursor >= len(self._items):
            return None
        item = self._items[self._cursor]
        self._cursor += 1
        return item


#: The PC's regional date reading. "us" reads month/day, "sv" reads ISO and
#: day/month, as a Swedish Windows does, and misreads a US date silently.
REGION = {"dates": "us"}


def _parse_date(raw: str) -> dt.datetime:
    patterns = {"us": ("%m/%d/%Y %I:%M %p", "%Y-%m-%d %H:%M"),
                "sv": ("%Y-%m-%d %H:%M", "%d/%m/%Y %I:%M %p", "%d/%m/%Y %H:%M")}[REGION["dates"]]
    for pattern in patterns:
        try:
            return dt.datetime.strptime(raw.strip(), pattern)
        except ValueError:
            continue
    raise FakeComError(f"Cannot parse the date {raw!r}.")


class Folders(Collection):
    def __init__(self, parent: Folder) -> None:
        super().__init__()
        self._parent = parent

    def Add(self, name: str, kind: int = MAIL_ITEM) -> Folder:  # noqa: N802
        if any(f.Name.lower() == name.lower() for f in self._items):
            raise FakeComError("Cannot create the folder. A folder with that name already exists.")
        folder = Folder(self._parent._mailbox, name, kind, store=self._parent.Store, parent=self._parent)
        self._items.append(folder)
        return folder


class Folder:
    def __init__(self, mailbox: Mailbox, name: str, kind: int = MAIL_ITEM, *, store: Store | None, parent: Folder | None) -> None:
        self._mailbox = mailbox
        self.Name = name
        self.DefaultItemType = kind
        self.EntryID = _entry_id()
        self.Store = store
        self.Parent = parent
        self.Folders = Folders(self)
        self._items: list[Any] = []

    @property
    def StoreID(self) -> str:  # noqa: N802
        return self.Store.StoreID if self.Store else ""

    @property
    def FolderPath(self) -> str:  # noqa: N802
        parts, folder = [], self
        while folder is not None:
            parts.append(folder.Name)
            folder = folder.Parent
        return "\\\\" + "\\".join(reversed(parts))

    @property
    def Items(self) -> Items:  # noqa: N802
        return Items(self._items, self._mailbox.restricts, self)

    @property
    def UnReadItemCount(self) -> int:  # noqa: N802
        return sum(1 for item in self._items if getattr(item, "UnRead", False))

    def _add(self, item: Any) -> None:
        item.Parent = self
        if not item.EntryID:
            item.EntryID = _entry_id()
        self._items.append(item)

    def _remove(self, item: Any) -> None:
        self._items.remove(item)

    def Delete(self) -> None:  # noqa: N802
        if self.Parent is None:
            raise FakeComError("The root folder cannot be deleted.")
        self.Parent.Folders._items.remove(self)

    def walk(self):
        yield self
        for child in self.Folders:
            yield from child.walk()


class Store:
    DEFAULTS = {6: "Inbox", 5: "Sent Items", 16: "Drafts", 3: "Deleted Items", 23: "Junk Email", 4: "Outbox", 9: "Calendar",
                10: "Contacts", 13: "Tasks", 12: "Notes", 11: "Journal", 20: "Sync Issues", 25: "RSS Feeds"}

    def __init__(self, mailbox: Mailbox, name: str, *, exchange: bool) -> None:
        self.DisplayName = name
        self.StoreID = "0000000038A1BB1005E5101AA1BB08002B2A56C20000" + f"{next(_ids):032X}"
        self.ExchangeStoreType = 0 if exchange else 3
        self.FilePath = "" if exchange else "C:\\Users\\you\\Documents\\Outlook Files\\personal.pst"
        self._root = Folder(mailbox, name, store=self, parent=None)
        self._defaults: dict[int, Folder] = {}

    def GetRootFolder(self) -> Folder:  # noqa: N802
        return self._root

    def GetDefaultFolder(self, number: int) -> Folder:  # noqa: N802
        if number not in self._defaults:
            raise FakeComError("The attempted operation failed. An object could not be found.")
        return self._defaults[number]

    def _make(self, number: int, kind: int = MAIL_ITEM) -> Folder:
        folder = self._root.Folders.Add(self.DEFAULTS[number], kind)
        self._defaults[number] = folder
        return folder


class Namespace:
    def __init__(self, mailbox: Mailbox) -> None:
        self._mailbox = mailbox
        self.Type = "MAPI"

    @property
    def Stores(self) -> Collection:  # noqa: N802
        return Collection(self._mailbox.stores)

    @property
    def Folders(self) -> Collection:  # noqa: N802
        return Collection([store.GetRootFolder() for store in self._mailbox.stores])

    @property
    def Accounts(self) -> Collection:  # noqa: N802
        return Collection(self._mailbox.accounts)

    @property
    def CurrentUser(self) -> Recipient:  # noqa: N802
        return Recipient(self._mailbox, self._mailbox.owner_address)

    def GetDefaultFolder(self, number: int) -> Folder:  # noqa: N802
        return self._mailbox.stores[0].GetDefaultFolder(number)

    def _find(self, entry_id: str) -> Any:
        for store in self._mailbox.stores:
            for folder in store.GetRootFolder().walk():
                if folder.EntryID == entry_id:
                    return folder
                for item in folder._items:
                    if item.EntryID == entry_id:
                        return item
        raise FakeComError("The operation failed. An object could not be found.")

    def GetItemFromID(self, entry_id: str, store_id: str | None = None) -> Any:  # noqa: N802
        self._mailbox.lookups += 1
        found = self._find(entry_id)
        if isinstance(found, Folder):
            raise FakeComError("That is a folder.")
        return found

    def GetFolderFromID(self, entry_id: str, store_id: str | None = None) -> Folder:  # noqa: N802
        found = self._find(entry_id)
        if not isinstance(found, Folder):
            raise FakeComError("That is not a folder.")
        return found


class Mailbox:
    """Everything a profile holds: stores, accounts, the clock, and what was sent."""

    def __init__(self) -> None:
        self.owner_name = "Morgan Lee"
        self.owner_address = "morgan.lee@contoso.example"
        self.people = {
            "morgan.lee@contoso.example": "Morgan Lee",
            "priya.raman@contoso.example": "Priya Raman",
            "daniel.okafor@contoso.example": "Daniel Okafor",
            "it-helpdesk@contoso.example": "Contoso IT Helpdesk",
            "news@contoso.example": "Contoso Weekly",
            "sam.whitfield@contoso.example": "Sam Whitfield",
            "lena.fischer@contoso.example": "Lena Fischer",
            "anna.berg@fabrikam.example": "Anna Berg",
            "travel@contoso.example": "Contoso Travel",
        }
        #: How far the clock is ahead of this computer's.
        self._ahead = dt.timedelta(0)
        self.stores: list[Store] = []
        self.accounts: list[Account] = []
        self.sent: list[MailItem] = []
        #: Meeting invites, updates and cancellations sent: (subject, status, [addresses]).
        self.invites: list[tuple[str, int, list[str]]] = []
        self.purged: list[str] = []
        self.saves = 0
        self.lookups = 0
        self.applications = 0
        #: Every `Restrict` filter asked for, in order.
        self.restricts: list[str] = []

    def now(self) -> dt.datetime:
        """Local time, as Outlook keeps it, plus whatever a test moved it on."""
        return dt.datetime.now().replace(microsecond=0) + self._ahead

    def advance(self, minutes: float = 5) -> dt.datetime:
        self._ahead += dt.timedelta(minutes=minutes)
        return self.now()

    def person(self, address: str) -> tuple[str, str]:
        text = str(address or "").strip()
        match = re.search(r"<([^>]+)>", text)
        smtp = (match.group(1) if match else text).strip().lower()
        return self.people.get(smtp, smtp), smtp

    # Helpers for tests.

    def store(self, index: int = 0) -> Store:
        return self.stores[index]

    def folder(self, path: str, store: int = 0) -> Folder:
        """A folder by its path below the store root: "Inbox/Projects"."""
        folder = self.stores[store].GetRootFolder()
        for part in path.split("/"):
            folder = folder.Folders.Item(part)
        return folder

    def subjects(self, path: str, store: int = 0) -> list[str]:
        return [item.Subject for item in self.folder(path, store)._items]

    def find(self, subject: str) -> MailItem:
        for store in self.stores:
            for folder in store.GetRootFolder().walk():
                for item in folder._items:
                    if item.Subject == subject:
                        return item
        raise KeyError(subject)

    def find_appointment(self, subject: str) -> AppointmentItem:
        for store in self.stores:
            for folder in store.GetRootFolder().walk():
                for item in folder._items:
                    if isinstance(item, AppointmentItem) and item.Subject == subject:
                        return item
        raise KeyError(subject)

    def deliver(self, path: str = "Inbox", **fields: Any) -> MailItem:
        """New mail arriving in a folder now."""
        item = MailItem(self, received=self.now(), **fields)
        self.folder(path)._add(item)
        return item


def _when(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 11, day, hour, minute)


def seed() -> Mailbox:
    """Morgan Lee's work mailbox, and a small PST."""
    box = Mailbox()
    work = Store(box, "morgan.lee@contoso.example", exchange=True)
    box.stores.append(work)
    box.accounts.append(Account("morgan.lee@contoso.example", "morgan.lee@contoso.example", work))
    inbox = work._make(6)
    for number in (5, 16, 3, 23, 4, 20, 25):
        work._make(number)
    work._make(9, APPOINTMENT_ITEM)
    work._make(10, CONTACT_ITEM)
    work._make(13, TASK_ITEM)
    work._make(12, NOTE_ITEM)
    work._make(11, JOURNAL_ITEM)
    work.GetRootFolder().Folders.Add("Conversation History")
    work.GetRootFolder().Folders.Add("Archive")
    inbox.Folders.Add("Projects")

    def put(path: str, **fields: Any) -> MailItem:
        item = MailItem(box, **fields)
        box.folder(path)._add(item)
        return item

    me = box.owner_address
    put("Inbox", subject="Q4 budget review", sender="priya.raman@contoso.example", to=[me], cc=["sam.whitfield@contoso.example"],
        received=_when(17, 9, 12), message_id="<budget-q4@contoso.example>",
        body="Hi Morgan,\n\nThe Q4 budget is attached. Please review the travel line before Thursday.\n\nPriya",
        html="<html><body><p>Hi Morgan,</p><p>The Q4 budget is attached. Please review the <b>travel line</b> before Thursday.</p><p>Priya</p></body></html>",
        attachments=[Attachment("q4-budget.pdf", PDF, mime="application/pdf")])
    put("Inbox", subject="Contoso Weekly: new parking rules", sender="news@contoso.example", to=[me], received=_when(17, 11, 0),
        message_id="<weekly-47@contoso.example>", unread=True,
        body="Contoso Weekly\n\nParking moves to level 2 from December 1.",
        html=("<html><body><img src=\"cid:logo-weekly@contoso.example\" alt=\"Contoso Weekly\" width=\"120\" height=\"40\">"
              "<h1>New parking rules</h1><p>Parking moves to level 2 from December 1.</p></body></html>"),
        attachments=[Attachment("logo.png", PNG, mime="image/png", cid="logo-weekly@contoso.example")])
    put("Inbox", subject="Launch checklist", sender="daniel.okafor@contoso.example", to=[me], received=_when(18, 8, 30),
        message_id="<launch-1@contoso.example>", body="Morgan, can you own the comms items on the launch checklist?\n\nDaniel")
    put("Sent Items", subject="RE: Launch checklist", sender=me, to=["daniel.okafor@contoso.example"], received=_when(18, 9, 5),
        message_id="<launch-2@contoso.example>", in_reply_to="<launch-1@contoso.example>", references="<launch-1@contoso.example>",
        body="Yes, I will take the comms items.\n\nMorgan")
    put("Inbox", subject="RE: Launch checklist", sender="daniel.okafor@contoso.example", to=[me], received=_when(18, 10, 40),
        message_id="<launch-3@contoso.example>", in_reply_to="<launch-2@contoso.example>",
        references="<launch-1@contoso.example> <launch-2@contoso.example>", unread=True,
        body="Great, thanks. The press note goes out Monday.\n\nDaniel")
    put("Inbox", subject="Contract renewal for Fabrikam", sender="anna.berg@fabrikam.example", to=[me], received=_when(18, 14, 15),
        message_id="<renewal-77@fabrikam.example>", flagged=True,
        body="Hello Morgan,\n\nOur contract renews on January 1. Can we meet next week to go over the terms?\n\nAnna Berg\nFabrikam")
    put("Inbox", subject="Lunch on Friday?", sender="lena.fischer@contoso.example", to=[me], received=_when(19, 12, 1),
        message_id="<lunch-fri@contoso.example>", unread=True, body="The new place on Pine Street? 12:30?")
    put("Inbox", subject="IT: password expiry notice", sender="it-helpdesk@contoso.example", to=[me], received=_when(19, 15, 30),
        message_id="<pw-expiry@contoso.example>", body="Your password expires in 14 days. Change it from the company portal.")
    put("Inbox", subject="Travel approval", sender="travel@contoso.example", to=[me], cc=["priya.raman@contoso.example"],
        received=_when(19, 16, 45), message_id="<travel-512@contoso.example>", body="Your trip to the Berlin office on Dec 8 is approved.")
    meeting = Item(box, klass=OL_MEETING, subject="Invitation: Design review")
    meeting.ReceivedTime = meeting.LastModificationTime = _when(19, 17, 0)
    box.folder("Inbox")._add(meeting)
    put("Inbox/Projects", subject="Project Falcon kickoff notes", sender="sam.whitfield@contoso.example", to=[me],
        received=_when(16, 10, 0), message_id="<falcon-kickoff@contoso.example>", body="Notes from the Falcon kickoff are below.")
    put("Sent Items", subject="Slides for Monday", sender=me, to=["priya.raman@contoso.example"], received=_when(19, 9, 0),
        message_id="<slides-mon@contoso.example>", body="Slides attached in the team folder.")
    put("Drafts", subject="Offsite agenda", sender=me, to=["sam.whitfield@contoso.example"], received=_when(19, 18, 0), sent=False,
        body="Draft agenda for the offsite.")
    put("Deleted Items", subject="Old newsletter", sender="news@contoso.example", to=[me], received=_when(10, 9, 0),
        message_id="<weekly-45@contoso.example>", body="Last week's news.")
    put("Archive", subject="2025 planning recap", sender="priya.raman@contoso.example", to=[me], received=_when(2, 9, 0),
        message_id="<recap-2025@contoso.example>", body="A recap of the 2025 planning sessions.")
    calendar = box.folder("Calendar")
    team = calendar.Folders.Add("Team holidays", APPOINTMENT_ITEM)
    standup = AppointmentItem(box, subject="Team standup", start=_when(2, 9, 0), end=_when(2, 9, 15), location="Teams",
                              organizer="priya.raman@contoso.example",
                              attendees=[me, "daniel.okafor@contoso.example", "sam.whitfield@contoso.example"])
    standup.repeat(kind=OL_WEEKLY, days=2 | 4 | 8 | 16 | 32)
    calendar._add(standup)
    moved = standup.GetRecurrencePattern().GetOccurrence(_when(25, 9, 0))
    moved.Start, moved.End = _when(25, 9, 30), _when(25, 9, 45)
    moved.Save()
    standup.GetRecurrencePattern().GetOccurrence(_when(26, 9, 0)).Delete()
    calendar._add(AppointmentItem(box, subject="Design review", start=_when(27, 13, 0), end=_when(27, 14, 0), location="Room 4",
                                  body="Walk through the new onboarding screens.",
                                  attendees=["priya.raman@contoso.example", "daniel.okafor@contoso.example"],
                                  optional=["sam.whitfield@contoso.example"]))
    calendar._add(AppointmentItem(box, subject="Dentist", start=dt.datetime(2026, 11, 30, 8, 0), end=dt.datetime(2026, 11, 30, 9, 0),
                                  private=True))
    calendar._add(AppointmentItem(box, subject="Berlin office", start=dt.datetime(2026, 12, 8), end=dt.datetime(2026, 12, 9),
                                  all_day=True, busy=3))
    team._add(AppointmentItem(box, subject="Office closed", start=dt.datetime(2026, 12, 24), end=dt.datetime(2026, 12, 26),
                              all_day=True, busy=0))

    personal = Store(box, "Personal Folders", exchange=False)
    box.stores.append(personal)
    personal._make(6)
    personal._make(3)
    put_pst = MailItem(box, subject="Receipt for a desk lamp", sender="orders@shop.example", to=[me], received=_when(12, 20, 0),
                       message_id="<lamp@shop.example>", body="Thanks for your order.")
    personal.GetDefaultFolder(6)._add(put_pst)
    return box


#: The mailbox `Application()` opens when no other is given. Built on first use.
_DEFAULT: Mailbox | None = None


def default_mailbox() -> Mailbox:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = seed()
    return _DEFAULT


class Application:
    """`Outlook.Application`. Pass a `Mailbox` to use one of your own."""

    def __init__(self, mailbox: Mailbox | None = None) -> None:
        self._mailbox = mailbox or default_mailbox()
        self._mailbox.applications += 1
        self.Name = "Outlook"
        self.Version = "16.0.0.0 (stand-in)"
        self.Session = Namespace(self._mailbox)

    def GetNamespace(self, kind: str) -> Namespace:  # noqa: N802
        if kind != "MAPI":
            raise FakeComError("Only MAPI is supported.")
        return self.Session

    def CreateItem(self, kind: int) -> Any:  # noqa: N802
        if kind == APPOINTMENT_ITEM:
            return self.Session.GetDefaultFolder(9).Items.Add(APPOINTMENT_ITEM)
        if kind != 0:
            raise FakeComError("Only mail items and appointments are made here.")
        return MailItem(self._mailbox, sent=False)
