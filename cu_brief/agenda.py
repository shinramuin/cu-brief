"""A dated local timetable with source evidence. No refresh or account access."""

import json
import re
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from pathlib import Path
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from .attention import CLOSED
from .calendar_time import ZONE, instant, interval
from .common import Problem

AgendaView = Literal["all", "events", "deadlines", "assessments"]
DisplayZone = Literal[
    "desktop",
    "Europe/Moscow",
    "UTC",
    "Europe/London",
    "Asia/Yekaterinburg",
    "Asia/Novosibirsk",
]

_ROOM = r"[A-ZА-ЯЁ]\d{2,4}"
_LOCATION_SUFFIX = re.compile(
    rf"(?:{_ROOM}(?:\s*\+\s*{_ROOM})*(?: \([^\n()]{{1,60}}\))?|(?i:онлайн|online))"
)


def _zone(folder, choice):
    if choice != "desktop":
        return ZoneInfo(choice)
    settings = folder / "desktop-preferences.json"
    try:
        if settings.is_file():
            with settings.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) <= 65536:
                prefs = json.loads(raw)
                if prefs.get("version") == 2:
                    value = prefs["dates"]["zone"]
                    for name in get_args(DisplayZone)[1:]:
                        if value == name.split("/")[-1].lower():
                            return ZoneInfo(name)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return ZONE


@cache
def _terms():
    try:
        return json.loads(
            Path(__file__)
            .with_name("assessment_terms.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as error:
        raise Problem(
            "Reinstall CU Brief to restore assessment title matching"
        ) from error


def _assessment(title, lms):
    terms = _terms()
    for word in re.findall(r"[^\W_]+", title.lower().replace("ё", "е")):
        if word in terms["words"] or (lms and word in terms["lms_only"]):
            return True
        if word.startswith(tuple(terms["prefixes"])):
            return True
        if any(
            word.startswith(p) and re.fullmatch(r"[0-9]*", word[len(p) :])
            for p in terms["numbered"]
        ):
            return True
    return False


def _freshness(value, now, ok):
    previous = instant(value)
    if not previous:
        return "unavailable"
    elapsed = now - previous.astimezone(UTC)
    return "fresh" if ok and timedelta(0) <= elapsed < timedelta(days=1) else "stale"


def source_status(db, now, keys):
    """Report the last successful import independently of the most recent attempt."""
    sources = {}
    for key in keys:
        row = db.execute(
            "SELECT result,success FROM runs WHERE source=?", (key,)
        ).fetchone()
        result = row["result"] if row else "never synced"
        last = row["success"] if row and row["success"] else None
        sources[key] = {
            "result": result,
            "last_success": last,
            "freshness": _freshness(last, now, result == "ok"),
        }
    return sources


def _sources(db, now, keys=("lms", "yandex")):
    sources = source_status(db, now, keys)
    lms = sources["lms"]
    lms["deadline_freshness"] = lms["freshness"]
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lms_deadlines'"
    ).fetchone():
        check = db.execute(
            "SELECT checked,total,changed,missing,pending FROM lms_deadlines WHERE singleton=1"
        ).fetchone()
        if check:
            lms["deadline_check"] = dict(check)
            lms["deadline_freshness"] = _freshness(
                check["checked"], now, not check["changed"] and not check["missing"]
            )
    return sources


def _context(row):
    if row["source"] == "lms":
        from .submission_evidence import assignment_location

        course, _, _ = assignment_location(row)
        name = re.search(r"^course: id:[^\n]*\nname: (.*)$", row["body"], re.MULTILINE)
        return {
            "course_id": int(course) if course and len(course) <= 19 else None,
            "course": name[1].strip() if name else row["channel"],
        }
    from .entry import calendar_value

    room = re.search(r"^(?:LOCATION|location):[ \t]*(.+)$", row["body"], re.MULTILINE)
    data = {"calendar": row["channel"], "location": ""}
    if room and room[1].strip():
        data.update(location=calendar_value(room[1].strip()), location_from="calendar")
    elif row["kind"] == "event":
        # CU timetable exports often put rooms in SUMMARY with no LOCATION.
        # A comma alone does not identify a room. Keep the original label too.
        _, separator, suffix = row["title"].rpartition(", ")
        if separator and _LOCATION_SUFFIX.fullmatch(suffix.strip()):
            data.update(location=suffix.strip(), location_from="title")
    return data


def _format(moment, all_day):
    if moment is None:
        return None
    return moment.date().isoformat() if all_day else moment.isoformat()


def _status(event, start, end, today, now, all_day):
    if not event:
        late = start.date() < today if all_day else start.astimezone(UTC) < now
        return "overdue" if late else "upcoming"
    if start.astimezone(UTC) > now:
        return "upcoming"
    if end:
        current = end.astimezone(UTC) > now
    else:
        current = start.date() == today if all_day else start.astimezone(UTC) == now
    return "current" if current else "past"


def _open_rows(db, *, assignments_only=False):
    # +source keeps SQLite on the much smaller kind index even on an
    # unanalyzed archive. Filter closed work before materializing long bodies.
    closed = tuple(sorted(CLOSED | {"failed"}))
    kinds = (
        ("assignment",)
        if assignments_only
        else ("assignment", "event", "calendar task")
    )
    sources = ("lms",) if assignments_only else ("lms", "yandex")
    return db.execute(
        f"""SELECT id,source,kind,title,url,channel,state,due,
            CASE WHEN kind='event' THEN body ELSE substr(body,1,8000) END AS body
            FROM records WHERE +source IN ({",".join("?" for _ in sources)})
            AND kind IN ({",".join("?" for _ in kinds)})
            AND lower(state) NOT IN ({",".join("?" for _ in closed)})""",
        (*sources, *kinds, *closed),
    )


def _work_page(rows, offset, limit):
    page = {"next_offset": None}
    for kind in ("upcoming", "overdue", "undated"):
        late = kind == "overdue"
        # A tie always opens the lowest record ID first, just as on desktop.
        ordered = sorted(
            (r for r in rows if r[0] == kind),
            key=lambda r: (r[1], -r[2]["id"] if late else r[2]["id"]),
            reverse=late,
        )
        page[kind] = {
            "total": len(ordered),
            "items": [item for _, _, item in ordered[offset : offset + limit]],
        }
        if len(ordered) > offset + limit:
            page["next_offset"] = offset + limit
    return page


def with_open_work(
    archive, result, *, selected=False, zone="desktop", offset=0, at=None
):
    """Annotate course results from the same read transaction, without changing grades."""
    if (
        zone not in get_args(DisplayZone)
        or type(offset) is not int
        or not 0 <= offset < 2**31
    ):
        raise Problem("Invalid course work timezone or page")
    if result is None:
        return None
    display = _zone(archive.folder, zone)
    now = (at or datetime.now(UTC)).astimezone(UTC)
    today = now.astimezone(display).date()
    single = "courses" not in result
    selected = selected or single
    courses = [result] if single else result["courses"]
    groups = {c["id"]: [] for c in courses}
    unlinked = []
    for row in _open_rows(archive.db, assignments_only=True):
        course_id = _context(row)["course_id"]
        rows = groups.get(course_id)
        if rows is None:
            if selected:
                continue
            rows = unlinked
        times = interval(row["due"], row["body"], display)
        item = {key: row[key] for key in ("id", "title", "url", "state")}
        if times:
            start, end, all_day = times
            bucket = _status(False, start, end, today, now, all_day)
            item.update(due_at=_format(start, all_day), all_day=all_day)
            stamp = start.astimezone(UTC)
        else:
            bucket = "undated"
            item.update(due_at=None, unreadable_date=bool(row["due"]))
            stamp = None
        if rows is unlinked:
            item["course_id"] = course_id
        rows.append((bucket, stamp, item))
    status = {
        "timezone": display.key,
        "today": today.isoformat(),
        "lms": _sources(archive.db, now, ("lms",))["lms"],
    }
    if not selected:
        status["unlinked"] = _work_page(unlinked, offset, 1)
    annotated = [
        {**c, "open_work": _work_page(groups[c["id"]], offset, 10 if selected else 1)}
        for c in courses
    ]
    return {
        **(annotated[0] if single else {"courses": annotated}),
        "work_status": status,
    }


def agenda(
    archive,
    *,
    start_date="",
    days=2,
    view="all",
    zone="desktop",
    offset=0,
    limit=30,
    at=None,
):
    """Return each saved occurrence once, using half-open local calendar intervals."""
    if (
        type(days) is not int
        or not 1 <= days <= 91
        or type(offset) is not int
        or not 0 <= offset < 2**31
        or type(limit) is not int
        or not 1 <= limit <= 50
        or view not in get_args(AgendaView)
        or zone not in get_args(DisplayZone)
        or not isinstance(start_date, str)
        or (start_date and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", start_date))
    ):
        raise Problem("Invalid agenda date, filter or page")
    display = _zone(archive.folder, zone)
    now = (at or datetime.now(UTC)).astimezone(UTC)
    today = now.astimezone(display).date()
    try:
        first = date.fromisoformat(start_date) if start_date else today
        until = first + timedelta(days=days)
        lower = datetime.combine(first, time.min, display).astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise Problem("Use a valid agenda start date in YYYY-MM-DD format") from error

    overdue = undated = unreadable = 0
    hits = []
    simultaneous = Counter()
    for row in _open_rows(archive.db):
        event = row["kind"] == "event"
        times = interval(row["due"], row["body"], display)
        if not times:
            if event:
                unreadable += 1
            else:
                undated += 1
            continue
        start, end, all_day = times
        timing = _status(event, start, end, today, now, all_day)
        overdue += timing == "overdue"
        if start.date() >= until or (
            start.date() < first and not (event and end and end.astimezone(UTC) > lower)
        ):
            continue
        if (view == "deadlines" and event) or (view == "events" and not event):
            continue
        stamp = start.astimezone(UTC)
        if event and not all_day:
            simultaneous[stamp] += 1
        match = (event or row["source"] == "lms") and _assessment(
            row["title"], row["source"] == "lms"
        )
        if view == "assessments" and not match:
            continue
        item = {
            key: row[key] for key in ("id", "source", "kind", "title", "url", "state")
        }
        item.update(
            _context(row), all_day=all_day, timing=timing, assessment_candidate=match
        )
        if event:
            item.update(
                starts_at=_format(start, all_day), ends_at=_format(end, all_day)
            )
        else:
            item["due_at"] = _format(start, all_day)
        hits.append((stamp, not all_day, row["id"], item))

    hits.sort()
    items = []
    for stamp, timed, _, item in hits[offset : offset + limit]:
        if item["kind"] == "event" and timed and simultaneous[stamp] > 1:
            item["same_start"] = simultaneous[stamp]
        items.append(item)
    return {
        "timezone": display.key,
        "today": today.isoformat(),
        "start_date": first.isoformat(),
        "end_date": (until - timedelta(days=1)).isoformat(),
        "sources": _sources(archive.db, now),
        "overdue_total": overdue,
        "undated_total": undated,
        "unreadable_events": unreadable,
        "total": len(hits),
        "next_offset": offset + limit if len(hits) > offset + limit else None,
        "items": items,
    }
