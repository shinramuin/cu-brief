"""Calendar wall times, exclusive ends and local dates shared by offline readers."""

import re
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Moscow")

_FIELDS = re.compile(r"^(DTSTART|DTEND|end):[ \t]*(\S+)", re.MULTILINE)


def _parsed(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _local(parsed, zone):
    if parsed.tzinfo is not None:
        return parsed.astimezone(zone)
    # Choose the first occurrence of a repeated hour. Round-tripping through
    # UTC shifts a nonexistent spring wall time forward by the gap.
    return parsed.replace(tzinfo=zone).astimezone(UTC).astimezone(zone)


def instant(value, zone=ZONE):
    parsed = _parsed(value)
    try:
        return _local(parsed, zone) if parsed else None
    except (ValueError, OverflowError):
        return None


def _times(body):
    fields = {}
    for key, value in _FIELDS.findall(body):
        fields.setdefault(key, value)
    return fields.get("DTSTART", ""), fields.get("DTEND") or fields.get("end")


def _finish(start, end, occurrence, zone, floating):
    local_end = _parsed(end)
    if not local_end:
        return None
    if local_end.tzinfo is None and occurrence and not floating:
        # Legacy normalized occurrences may store the original wall properties
        # without their source zone. Apply the duration to the known instant.
        local_start = _parsed(start)
        if local_start and local_start.tzinfo is None:
            duration = local_end - local_start
            return (occurrence.astimezone(UTC) + duration).astimezone(zone)
        return _local(local_end, ZONE).astimezone(zone)
    return _local(local_end, zone)


def event_end(body, occurrence):
    """Return the end of a saved occurrence in Moscow for the attention brief."""
    try:
        return _finish(*_times(body), occurrence, ZONE, False)
    except (ValueError, OverflowError):
        return None


def interval(value, body, zone):
    """Match the native display_interval logic for floating and all-day dates."""
    parsed = _parsed(value)
    if not parsed:
        return None
    start, end = _times(body)
    all_day = len(value) in (8, 10) or len(start) == 8
    try:
        if all_day:
            day = parsed.date()
            when = datetime.combine(day, time.min, zone)
        else:
            when = _local(parsed, zone)
        timestamp = when.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    try:
        if all_day:
            finish = _parsed(end)
            if finish:
                delta = finish.date() - (_parsed(start) or parsed).date()
                finish = datetime.combine(day + delta, time.min, zone)
        else:
            finish = _finish(start, end, when, zone, parsed.tzinfo is None)
        if finish and finish.astimezone(UTC) <= timestamp:
            finish = None
    except (ValueError, OverflowError):
        finish = None
    return when, finish, all_day
