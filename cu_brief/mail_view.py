"""Read the letter and meeting notices from already archived mail."""

import re
from datetime import date, timedelta

from .common import stamp

# Keep entry requests bounded even for large forwarded messages and calendars.
MAX_BODY = 256 * 1024
PREVIEW = 1600
HEADERS = (
    "From",
    "To",
    "Cc",
    "Reply-To",
    "Date",
    "Message-ID",
    "In-Reply-To",
    "References",
)


def letter_text(body):
    """Recognize only the ordered header block written by import_message."""
    last, seen, offset = -1, set(), 0
    for line in body.splitlines(keepends=True):
        name, sep, _ = line.partition(": ")
        if not sep or name not in HEADERS or HEADERS.index(name) <= last:
            break
        last = HEADERS.index(name)
        seen.add(name)
        offset += len(line)
    if len(seen) >= 2 and seen.intersection(("Date", "Message-ID")):
        return body[offset:]
    return body


def _time(prop):
    if prop is None:
        return None
    value = prop.dt
    if not isinstance(value, date) or (
        prop.params.get("TZID") and getattr(value, "tzinfo", None) is None
    ):
        # An unresolved named timezone is not a floating local time.
        raise ValueError("Invalid calendar time")
    return value


def _event(event, method):
    start = _time(event["DTSTART"])
    end = _time(event.get("DTEND"))
    if (
        end is None
        and (length := event.get("DURATION")) is not None
        and isinstance(length.dt, timedelta)
    ):
        end = start + length.dt
    if end is not None and (type(end) is not type(start) or end <= start):
        raise ValueError("Invalid calendar interval")
    return {
        "summary": str(event.get("SUMMARY", "")).strip()[:320],
        "location": str(event.get("LOCATION", "")).strip()[:240],
        "start": stamp(start),
        "end": stamp(end),
        "recurring": "RRULE" in event or "RDATE" in event,
        "instance": "RECURRENCE-ID" in event,
        "cancelled": method == "CANCEL"
        or str(event.get("STATUS", "")).upper() == "CANCELLED",
    }


def _notice(payload):
    if not payload.endswith("END:VCALENDAR") or payload.count("BEGIN:VCALENDAR") != 1:
        return None
    # Invitations are untrusted. Never expand recurrence rules, follow URLs or
    # schedule anything. Limit parser work and keep malformed content readable.
    if payload.count("BEGIN:") > 128:
        return None
    try:
        from icalendar import Calendar

        calendar = Calendar.from_ical(payload)
        events = calendar.walk("VEVENT")
        if not events:
            return None
        method = str(calendar.get("METHOD", "")).upper()
        return {
            "method": method
            if method in {"REQUEST", "CANCEL", "PUBLISH", "REPLY"}
            else "",
            "total": len(events),
            "events": [_event(event, method) for event in events[:4]],
        }
    except Exception:  # noqa: BLE001 - malformed iCal must never block a letter
        # Calendar decoding and timezone errors must not block opening a letter.
        return None


def mail_preview(body, *, partial, attachment):
    """Return display fields without changing the saved record or its files."""
    text = body if partial or attachment else letter_text(body)
    notice = None
    if not partial and len(body) <= MAX_BODY:
        marker = re.search(r"(?m)^BEGIN:VCALENDAR\r?$", text)
        if marker and (not attachment or not text[: marker.start()].strip()):
            notice = _notice(text[marker.start() :].strip())
            if notice:
                text = text[: marker.start()]
    text = text.strip()
    return (
        {"preview_only": partial, "notice": notice},
        text[:PREVIEW],
        len(text) > PREVIEW or len(body) > MAX_BODY,
    )
