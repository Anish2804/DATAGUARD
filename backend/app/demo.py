"""Guards for running DATAGUARD as a public demo without accounts (PUBLIC_DEMO=true).

Limits are global, not per IP: client addresses behind a hosting proxy can be forged.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.errors import DataGuardError
from app.db.models import Dataset, ProcessingJob, SchemaBaseline, ValidationJob
from app.db.session import session_scope

COOKIE = "dg_visitor"
COOKIE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
MULTIPART_OVERHEAD = 64 * 1024
BUSY = "The public demo is busy right now. Please try again in a few minutes."
_WRITES = ("POST", "PUT", "PATCH", "DELETE")


class TooManyRequestsError(DataGuardError):
    status_code = 429
    code = "demo_busy"


class RequestTooLargeError(DataGuardError):
    status_code = 413
    code = "file_too_large"


class WriteLimiter:
    """Sliding windows over all visitors together."""

    def __init__(self) -> None:
        self._times: deque[float] = deque()
        self._lock = threading.Lock()

    def check(self, per_minute: int, per_hour: int) -> None:
        now = time.monotonic()
        with self._lock:
            while self._times and now - self._times[0] > 3600:
                self._times.popleft()
            last_minute = sum(1 for t in self._times if now - t <= 60)
            if last_minute >= per_minute or len(self._times) >= per_hour:
                raise TooManyRequestsError(BUSY)
            self._times.append(now)

    def reset(self) -> None:
        with self._lock:
            self._times.clear()


class JobQueue:
    """Runs inline jobs one at a time, so parallel jobs cannot exhaust a small instance's memory."""

    def __init__(self) -> None:
        self._run_lock = threading.Lock()
        self._count_lock = threading.Lock()
        self.waiting = 0

    def wrap(self, job: Callable[[str], str]) -> Callable[[str], str]:
        with self._count_lock:
            self.waiting += 1

        def run(job_id: str) -> str:
            try:
                with self._run_lock:
                    return job(job_id)
            finally:
                with self._count_lock:
                    self.waiting -= 1

        return run


writes = WriteLimiter()
jobs = JobQueue()


def visitor_from(request: Request) -> tuple[str, bool]:
    """Return (visitor token, is_new)."""
    token = request.cookies.get(COOKIE, "")
    return (token, False) if COOKIE_RE.fullmatch(token) else (secrets.token_urlsafe(32), True)


def check_shared_writes(settings: Settings) -> None:
    """The same limit across all instances, counted from what visitors created in the database."""
    now = datetime.now(UTC)
    last_minute = last_hour = 0
    with session_scope() as db:
        for cls in (Dataset, ValidationJob, ProcessingJob, SchemaBaseline):
            recent = func.count().filter(cls.created_at > now - timedelta(minutes=1))
            minute, hour = db.execute(
                select(recent, func.count()).where(cls.owner.is_not(None), cls.created_at > now - timedelta(hours=1))
            ).one()
            last_minute += minute
            last_hour += hour
    if last_minute >= settings.demo_writes_per_minute or last_hour >= settings.demo_writes_per_hour:
        raise TooManyRequestsError(BUSY)


def check_write(request: Request, settings: Settings) -> None:
    if request.method not in _WRITES:
        return
    length = request.headers.get("content-length", "")
    if request.method != "DELETE" and (request.headers.get("transfer-encoding") or not length.isdigit()):
        raise RequestTooLargeError("The public demo needs a Content-Length header")
    if length.isdigit() and int(length) > settings.max_upload_bytes + MULTIPART_OVERHEAD:
        raise RequestTooLargeError(f"The public demo accepts files up to {settings.max_upload_bytes // 10**6} MB")
    if request.method == "POST" and not request.url.path.endswith("/cancel"):
        if jobs.waiting >= settings.demo_max_waiting_jobs:
            raise TooManyRequestsError("Several jobs are already waiting. Please try again in a minute.")
    writes.check(settings.demo_writes_per_minute, settings.demo_writes_per_hour)
    if settings.stateless_instances and request.method == "POST":
        check_shared_writes(settings)
