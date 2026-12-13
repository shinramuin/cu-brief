"""Short-lived desktop query pipe. Each frame gets a fresh read-only snapshot."""

import json
from contextlib import closing

from .archive import Archive

MAX_REQUEST = 512
MAX_REPLY = 8 * 1024 * 1024


def _number(value, low=1, high=2**63 - 1):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        n = int(value)
        if low <= n <= high:
            return n
    raise ValueError("Invalid archive number")


def _read(args):
    # Never forward a frame to argparse, the shell, login, file or job actions.
    # Limit the interface to the read operations used by desktop views.
    options = {}
    match args:
        case ["entry", record]:
            from .entry import entry_details

            query, values = entry_details, (_number(record),)
        case ["time-thread", record, "--offset", offset, "--limit", limit]:
            from .discussion import thread_page

            query, values = (
                thread_page,
                (
                    _number(record),
                    _number(offset, 0, 2**31 - 1),
                    _number(limit, 1, 20),
                ),
            )
        case ["time-thread", record, "--nearby", "--limit", limit]:
            from .discussion import thread_page

            query, values = thread_page, (_number(record),)
            options = {"nearby": True, "limit": _number(limit, 1, 20)}
        case [
            "time-thread",
            record,
            ("--before" | "--after") as side,
            cursor,
            "--limit",
            limit,
        ]:
            from .discussion import thread_page

            query, values = thread_page, (_number(record),)
            options = {side[2:]: _number(cursor), "limit": _number(limit, 1, 20)}
        case [
            "review-messages",
            "--hours",
            hours,
            "--source",
            source,
            "--offset",
            offset,
            "--limit",
            limit,
        ]:
            from .message_review import review_messages

            query, values = (
                review_messages,
                (
                    _number(hours, 1, 336),
                    source,
                    _number(offset, 0, 2**31 - 1),
                    _number(limit, 1, 50),
                ),
            )
        case ["scores"]:
            from .standing import scorebook

            query, values = scorebook, ()
        case _:
            raise ValueError("Unknown desktop query")
    archive = Archive(readonly=True)
    with closing(archive.db):
        return query(archive, *values, **options)


def _reply(frame):
    try:
        data = _read(json.loads(frame))
        payload = json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        # A rare very large response can still use the ordinary CLI transport.
        return payload if len(payload) <= MAX_REPLY else b"~"
    except Exception:  # noqa: BLE001 - malformed requests or local data cannot enter logs
        return b"!"


def serve(source, output):
    """Use binary streams so Unicode and line endings are identical on Windows."""
    output.write(b"CU-READER/1\n")
    output.flush()
    while frame := source.readline(MAX_REQUEST + 1):
        if len(frame) > MAX_REQUEST or not frame.endswith(b"\n"):
            output.write(b"!\n")
            output.flush()
            return
        output.write(_reply(frame))
        output.write(b"\n")
        output.flush()
