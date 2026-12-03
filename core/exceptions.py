"""Typed errors.

Every failure the page must react to differently has its own `kind`, so the
page switches on a stable string instead of matching prose. The message is
for people; the kind is for code. No message ever contains a credential.
"""

from __future__ import annotations


class AthenaError(Exception):
    kind: str = "unknown"
    status_code: int = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "message": self.message}


class EgressDenied(AthenaError):
    """The network guard refused a destination."""

    kind = "egress-denied"
    status_code = 403


class InvalidURL(AthenaError):
    kind = "invalid-url"
    status_code = 400


class BadRequest(AthenaError):
    kind = "bad-request"
    status_code = 400


class NotFound(AthenaError):
    kind = "not-found"
    status_code = 404


class NetworkFailure(AthenaError):
    kind = "network"
    status_code = 502


class Conflict(AthenaError):
    """The thing changed since the caller last read it."""

    kind = "conflict"
    status_code = 409


class HostOnly(AthenaError):
    """A change to this computer, asked from another device (core/middleware.py)."""

    kind = "host-only"
    status_code = 403

    def __init__(self, message: str = "Change this on the computer Project Athena runs on.") -> None:
        super().__init__(message)
