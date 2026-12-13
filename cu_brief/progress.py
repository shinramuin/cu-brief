"""Per-job progress events. Never include remote text, URLs, paths or filenames."""

import os
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from contextvars import Context, ContextVar

_current = ContextVar("cu_brief_source_progress", default=None)
_stop = ContextVar("cu_brief_import_stop", default=None)


class StopRequested(BaseException):
    """Unwind through per-item error handlers, just like a keyboard interrupt."""


@contextmanager
def stop_when(event):
    token = _stop.set(event)
    try:
        yield
    finally:
        _stop.reset(token)


def checkpoint():
    """Only call between units of work or inside a rollback-safe transaction."""
    event = _stop.get()
    if event is not None and event.is_set():
        raise StopRequested


def submit_read(pool, fn, /, *args, **kwargs):
    """Share only the stop signal. Foreground progress stays with its owner."""
    checkpoint()
    event = _stop.get()

    def read():
        with stop_when(event):
            checkpoint()
            return fn(*args, **kwargs)

    return pool.submit(Context().run, read)


@contextmanager
def interruptible(db):
    """Allow a stop during long, rollback-safe SQLite setup on a new connection."""
    event = _stop.get()
    if event is None:
        yield
        return
    checkpoint()
    db.set_progress_handler(event.is_set, 8192)
    try:
        yield
    except sqlite3.OperationalError as exc:
        if (
            getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT
            and event.is_set()
        ):
            raise StopRequested from exc
        raise
    finally:
        db.set_progress_handler(None, 0)
    checkpoint()


@contextmanager
def desktop_control(emit):
    """A private, one-shot input pipe for this desktop child only.

    EOF (including the desktop closing) is not a request to stop. Read the
    descriptor directly so the waiter never holds Python's buffered stdin
    lock during interpreter shutdown. The foreground reader owns all SQLite
    access and acknowledges the request only after releasing its locks.
    """
    if emit is None or os.environ.pop("CU_BRIEF_CONTROL", "") != "stdin":
        yield
        return
    fd = sys.stdin.fileno()
    event = threading.Event()

    def listen():
        try:
            if os.read(fd, 1) == b"!":
                event.set()
        except OSError:
            pass

    threading.Thread(target=listen, name="import-control", daemon=True).start()
    emit({"control": "ready"})
    with stop_when(event):
        try:
            yield
        except StopRequested:
            emit({"control": "stopped"})
            raise


class SourceProgress:
    def __init__(self, source, emit):
        self.source = source
        self.emit = emit
        self.records = 0
        self.next_update = 0
        self.phase = "reading"
        self.during_history = False
        self.work = None

    def stage(self, stage, *, sign_in_required=False):
        self.work = None
        self.phase = stage
        self.publish(sign_in_required=sign_in_required)

    def publish(self, activity=None, *, sign_in_required=False):
        if self.emit:
            event = {
                "source": self.source,
                "stage": self.phase,
                "records": self.records,
            }
            if sign_in_required:
                event["sign_in_required"] = True
            if self.during_history:
                event["during_history"] = True
            if self.work:
                event["work"] = self.work
            if activity:
                event["activity"] = activity
            self.emit(event)

    def record(self):
        self.records += 1
        at = time.monotonic()
        if at >= self.next_update:
            self.publish()
            self.next_update = at + 1

    @contextmanager
    def monitor(self):
        # Nested document readers can report activity without receiving account
        # details or sharing progress between independent readers.
        token = _current.set(self if self.emit else None)
        try:
            yield
        finally:
            _current.reset(token)


def track(unit, values, *, total=None):
    """Report checked items, including unsuccessful ones, never their identities."""
    report = _current.get()
    if not report and _stop.get() is None:
        yield from values
        return
    if not report:
        for value in values:
            checkpoint()
            yield value
        return
    if unit not in {
        "chats",
        "tasks",
        "revisions",
        "courses",
        "articles",
        "links",
        "folders",
        "emails",
        "calendars",
        "files",
    }:
        raise ValueError("Invalid progress unit")
    if total is None:
        total = len(values)
    if not total:
        yield from values
        return
    outer = report.work
    report.work = {"unit": unit, "processed": 0, "total": total}
    report.publish()
    next_tick = time.monotonic() + 0.5
    try:
        for i, value in enumerate(values, 1):
            checkpoint()
            yield value
            report.work = {"unit": unit, "processed": i, "total": total}
            now = time.monotonic()
            if now >= next_tick or i == total:
                report.publish()
                next_tick = now + 0.5
    finally:
        report.work = outer


@contextmanager
def decoding(activity):
    report = _current.get()
    if report:
        report.publish(activity)
    try:
        yield
    finally:
        if report:
            report.publish()
