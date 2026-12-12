"""Candidate selection is local. Source messages remain available in the full index."""

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .archive import COLUMNS, VISIBLE_RECORD

ZONE = ZoneInfo("Europe/Moscow")
CLOSED = {
    "evaluated",
    "done",
    "completed",
    "cancelled",
    "canceled",
    "submitted",
    "review",
    "archived",
    "graded",
    "closed",
}
ACTION = re.compile(
    r"\b(?:submit|register|complete|fill out|please send|sign up|due by|deadline|resubmit|upload|bring|сда[тй]|сдать|сдайте|пришли|пришлите|заполн|зарегистрир|регистраци|дедлайн|перен[её]с|перенос|подайте|выберите|загрузите|необходимо|нужно|до\s+\d)",
    re.IGNORECASE,
)


def instant(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return (
            parsed.replace(tzinfo=ZONE)
            if not parsed.tzinfo
            else parsed.astimezone(ZONE)
        )
    except ValueError:
        return None


def event_end(body, occurrence):
    """Match the desktop's iCalendar and shared-calendar interval handling."""
    fields = {}
    for key, value in re.findall(
        r"^(DTSTART|DTEND|end):[ \t]*(\S+)", body, re.MULTILINE
    ):
        fields.setdefault(key, value)
    raw = fields.get("DTEND") or fields.get("end")
    end = instant(raw)
    if not end or not occurrence:
        return end
    start = fields.get("DTSTART")
    if start and instant(start):
        # The source records local calendar properties next to an offset-aware
        # occurrence. Anchor floating durations to that actual occurrence.
        local_start = datetime.fromisoformat(start)
        local_end = datetime.fromisoformat(raw)
        if local_start.tzinfo is None and local_end.tzinfo is None:
            try:
                return occurrence + (local_end - local_start)
            except OverflowError:
                return None
    return end


def attention(archive, days=7, at=None):
    today = (at or datetime.now(ZONE)).astimezone(ZONE)
    end = datetime.combine(today.date() + timedelta(days=days + 1), time.min, ZONE)
    recent = today - timedelta(days=14)
    # Allow for differences between the source's local date and its Moscow date.
    # Nonstandard dates and explicit statuses still take the full Python path.
    first_date = (recent.date() - timedelta(days=2)).isoformat()
    after_last_date = (today.date() + timedelta(days=3)).isoformat()
    data = {
        "assignments": [],
        "recently marked failed": [],
        "events": [],
        "messages to check": [],
    }
    sql = f"""SELECT {COLUMNS},
             CASE WHEN kind='event' THEN r.body ELSE substr(r.body,1,1600) END excerpt
      FROM records r
      WHERE kind IN ('assignment','calendar task','event','message','reply','comment','email')
        AND (kind IN ('assignment','calendar task','event') OR
             (state!='own' AND (state!='' OR (published>=? AND published<?) OR
               (published!='' AND published NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'))))
        AND {VISIBLE_RECORD}
      ORDER BY r.id"""
    for rec in archive.db.execute(sql, (first_date, after_last_date)):
        row = dict(rec)
        kind, state = row["kind"], row["state"].casefold()
        if state in CLOSED:
            continue
        due = instant(row["due"])
        if state == "failed":
            if due and today - timedelta(days=days) <= due <= today:
                data["recently marked failed"].append(row)
            continue
        if kind in {"assignment", "calendar task"}:
            if due and due >= end:
                continue
            if due:
                past = (
                    due.date() < today.date()
                    if len(row["due"]) in (8, 10)
                    else due < today
                )
                row["timing"] = "overdue" if past else "upcoming"
            else:
                row["timing"] = "date unclear" if row["due"] else "no listed deadline"
            data["assignments"].append(row)
        elif kind == "event":
            ends = event_end(row["excerpt"], due)
            row["excerpt"] = row["excerpt"][:1600]
            if (
                due
                and due < end
                and (
                    due >= today
                    or (ends and ends > today)
                    or (len(row["due"]) in (8, 10) and due.date() == today.date())
                )
            ):
                data["events"].append(row)
        elif state != "own":
            published = instant(row["published"])
            if (
                published
                and recent <= published <= today
                and ACTION.search(row["title"] + " " + row["excerpt"])
            ):
                data["messages to check"].append(row)
    for k in ("assignments", "events"):
        data[k].sort(
            key=lambda r: (
                instant(r["due"]) or datetime.max.replace(tzinfo=ZONE),
                r["title"],
            )
        )
    data["messages to check"].sort(key=lambda r: r["published"], reverse=True)
    return data


def md_text(value):
    return re.sub(r"([\\\[\]*_\x60<>])", r"\\\1", " ".join(str(value).split()))


def brief(archive, days=7):
    results = attention(archive, days)
    lines = [
        "# What needs my attention?",
        "",
        datetime.now(ZONE).strftime("As of %Y-%m-%d %H:%M Moscow time"),
        "",
    ]
    for category, items in results.items():
        lines.extend(["## " + category.capitalize(), ""])
        if not items:
            lines.append("No matching items in the indexed records.")
        for item in items:
            title = md_text(item["title"])
            title = f"[{title}]({item['url']})" if item["url"] else title
            extra = " · ".join(
                filter(
                    None,
                    [
                        md_text(item.get("timing", "")),
                        md_text(item["due"]),
                        md_text(item["channel"]),
                    ],
                )
            )
            lines.append(
                f"- {title} ({item['source']} #{item['id']})"
                + (" · " + extra if extra else "")
            )
        lines.append("")
    lines.extend(["## Source coverage", ""])
    for src, s in archive.status().items():
        lines.append(
            f"- {src} · {s['result']} · {s['records']} records · last successful sync {s.get('success') or 'never'} · {s['files_needing_extraction']} items with incomplete text"
        )
    return "\n".join(lines) + "\n"
