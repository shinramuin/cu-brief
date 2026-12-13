"""Candidate selection is local. Source messages remain available in the full index."""

import re
from datetime import datetime, time, timedelta

from .archive import COLUMNS, VISIBLE_RECORD
from .archive_schema import ATTENTION_EXCEPTION, MESSAGE_KINDS
from .calendar_time import ZONE, event_end, instant
from .discussion import message_preview
from .mail_view import letter_text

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
    r"\b(?:"
    r"(?:submit|register|complete|fill out|please (?:send|confirm|reply|attach|select)|"
    r"sign up|due by|deadline|resubmit|upload|bring|hand in|book a slot)\b"
    r"|сда(?:ть|й|ча)|пришли|заполн|зарегистрир|регистраци|дедлайн|перен[её]с|перенос"
    r"|подайте|выберите|загрузите|необходимо|нужно|запишитесь|отправьте|прикрепите|подтвердите"
    r"|пройдите(?= (?:опрос|тест|анкет|регистраци))|принесите|срок сдачи"
    r"|(?P<until>до\s+\d{1,4}(?::\d{2}|[./]\d{1,2}(?:[./]\d{2,4})?)?(?!\d))"
    r")",
    re.IGNORECASE,
)
_RANGE_START = re.compile(
    r"\b(?:с|от)\s+\d{1,2}(?:[:.]\d{2})?(?:\s*\(?(?:мск|msk|utc)\)?)?\s+$",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"\s*(?:%|₽|руб|балл|минут|час(?:ов|а)?\b|секунд|участник|человек|раз\b)",
    re.IGNORECASE,
)


def _cue(text):
    for match in ACTION.finditer(text):
        # A timetable interval or an upper bound on a score is not a request.
        # A later clause in this same message can still carry an actual cue.
        if match["until"] and (
            _RANGE_START.search(text, max(0, match.start() - 48), match.start())
            or _AMOUNT.match(text, match.end())
        ):
            continue
        return match
    return None


def message_evidence(row):
    # Match the two fields independently. Never splice a title ending in
    # "please" and a message starting with "send" into an invented request.
    title = row["title"]
    text = row["excerpt"]
    if row["source"] == "mail":
        text = letter_text(text)
        if text.startswith("BEGIN:VCALENDAR"):
            text = ""
        else:
            text = text.partition("\nBEGIN:VCALENDAR")[0]
    if row["source"] == "time":
        text, _ = message_preview(text, 1600)
    text = " ".join(text.split())
    match = _cue(title)
    field = "title"
    if not match:
        match = _cue(text)
        field = "excerpt"
    if not match:
        return None
    original = match.string
    first, end = match.span()
    # The shared detector uses stems. Show the original word, up to 40 chars.
    while end < min(len(original), first + 40) and original[end].isalnum():
        end += 1
    cue = original[first : min(end, first + 40)]
    start = (
        min(max(first - 95, 0), max(len(text) - 318, 0)) if field == "excerpt" else 0
    )
    excerpt = ("…" if start else "") + text[start : start + 318]
    if len(text) > start + 318:
        excerpt += "…"
    return field, cue, excerpt


# The date index covers ordinary messages. Keep the partial index for legacy
# dates and explicit statuses available even when browsing only recent posts.
RECENT_MESSAGE_IDS = f"""SELECT id FROM records WHERE kind IN {MESSAGE_KINDS} AND state!='own'
    AND published>=? AND published<?
    UNION ALL
    SELECT id FROM records WHERE {ATTENTION_EXCEPTION}"""


def message_bounds(start, end):
    # Allow for differences between the recorded date and the local date.
    return (
        (start.date() - timedelta(days=2)).isoformat(),
        (end.date() + timedelta(days=3)).isoformat(),
    )


def attention(archive, days=7, at=None):
    today = (at or datetime.now(ZONE)).astimezone(ZONE)
    end = datetime.combine(today.date() + timedelta(days=days + 1), time.min, ZONE)
    recent = today - timedelta(days=14)
    data = {
        "assignments": [],
        "recently marked failed": [],
        "events": [],
        "messages to check": [],
    }
    # Keep the bounded date scan separate from rare legacy/status rows.
    # An IN subquery deduplicates ids before reading bodies and checking membership.
    sql = f"""SELECT {COLUMNS},
             CASE WHEN kind='event' THEN r.body ELSE substr(r.body,1,1600) END excerpt
      FROM records r
      WHERE r.id IN (
          SELECT id FROM records WHERE kind IN ('assignment','calendar task','event')
          UNION ALL
          {RECENT_MESSAGE_IDS}
        )
        AND {VISIBLE_RECORD}
      ORDER BY r.id"""
    for rec in archive.db.execute(sql, message_bounds(recent, today)):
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
            if published and recent <= published <= today and message_evidence(row):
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
