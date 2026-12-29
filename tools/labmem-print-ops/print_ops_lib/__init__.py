"""Core backend package for LabMem 3D Print Ops (`labmem-print-ops`).

Pure Python 3 standard library implementation providing SQLite persistence,
strict role-based access control (RBAC), Bambu telemetry ingestion, Feishu
CardKit 2.0 builders, CLI automation, and an HTTP + SSE dashboard server.
"""

from __future__ import annotations

import datetime as dt

__all__ = [
    "PrintOpsError",
    "ValidationError",
    "PermissionDeniedError",
    "NotFoundError",
    "ConflictError",
    "utc_now",
    "utc_iso",
    "utc_day_tag",
]


class PrintOpsError(Exception):
    """Base domain exception with an associated HTTP status code."""

    status_code: int = 400

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class ValidationError(ValueError, PrintOpsError):
    """Raised when caller input fails validation (HTTP 400)."""

    status_code: int = 400


class PermissionDeniedError(PermissionError, PrintOpsError):
    """Raised when an actor lacks permission for an operation (HTTP 403)."""

    status_code: int = 403


class NotFoundError(LookupError, PrintOpsError):
    """Raised when a requested resource does not exist (HTTP 404)."""

    status_code: int = 404


class ConflictError(ValueError, PrintOpsError):
    """Raised on conflicting state or version mismatch (HTTP 409)."""

    status_code: int = 409


def utc_now() -> dt.datetime:
    """Return the current timezone-aware UTC datetime truncated to seconds."""
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def utc_iso(value: dt.datetime | None = None) -> str:
    """Format a datetime (or now) as an ISO-8601 UTC string ending with Z."""
    target = value or utc_now()
    return target.astimezone(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_day_tag(value: dt.datetime | None = None) -> str:
    """Return YYYYMMDD in UTC for deterministic sequential IDs."""
    target = value or utc_now()
    return target.astimezone(dt.UTC).strftime("%Y%m%d")
