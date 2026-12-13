"""Recognize complete calendar responses before reconciling archived records."""

from datetime import date, datetime

from ..common import Problem, stamp

INCOMPLETE = "Calendar returned an incomplete collection"
INVALID = "Calendar returned invalid event data"
COMPONENTS = {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}


def _id(value):
    return (
        isinstance(value, (str, int))
        and not isinstance(value, bool)
        and bool(str(value).strip())
        and "/" not in str(value)
    )


def _rows(payload, key):
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not _id(row.get("id")) for row in rows
    ):
        raise Problem(INCOMPLETE)
    for field in ("hasMore", "has-more", "truncated"):
        if field in payload and payload[field] is not False:
            raise Problem(INCOMPLETE)
    for field in ("total", "totalCount"):
        if field in payload and str(payload[field]) != str(len(rows)):
            raise Problem(INCOMPLETE)
    return rows


def layers(payload):
    rows = _rows(payload, "layers")
    if (
        not rows
        or len({str(row["id"]) for row in rows}) != len(rows)
        or any(
            not isinstance(row.get("name"), str)
            or not isinstance(row.get("isOwner"), bool)
            for row in rows
        )
    ):
        raise Problem(INCOMPLETE)
    return rows


def shared_events(payload):
    rows = _rows(payload, "events")
    for row in rows:
        try:
            datetime.fromisoformat(stamp(row.get("start")))
        except (ValueError, TypeError, OverflowError, OSError):
            raise Problem(INVALID) from None
    return rows


def components(cal):
    # The iCalendar parser can keep broken properties and still return a
    # calendar. Validate *all* identities and recurrence dates before writing.
    if cal.name != "VCALENDAR" or not cal.get("VERSION"):
        raise Problem(INCOMPLETE)
    seen = set()
    rows = []
    for event in cal.walk():
        if event.name not in COMPONENTS:
            continue
        uid = event.get("UID")
        if not isinstance(uid, str) or not uid.strip():
            raise Problem(INVALID)
        for field in ("DTSTART", "DTEND", "DUE", "RECURRENCE-ID"):
            if field in event and not isinstance(
                getattr(event[field], "dt", None), date
            ):
                raise Problem(INVALID)
        if (
            event.name == "VEVENT"
            and "DTSTART" not in event
            and event.get("STATUS") != "CANCELLED"
        ):
            raise Problem(INVALID)
        if any(
            field in {"RDATE", "EXDATE", "RRULE", "EXRULE", "DURATION"}
            for field, _ in event.errors
        ):
            raise Problem(INVALID)
        rule = event.get("RRULE")
        if rule is not None and (not isinstance(rule, dict) or not rule.get("FREQ")):
            raise Problem(INVALID)
        key = event.name, str(uid), getattr(event.get("RECURRENCE-ID"), "dt", None)
        if key in seen:
            raise Problem(INVALID)
        seen.add(key)
        rows.append(event)
    return rows
