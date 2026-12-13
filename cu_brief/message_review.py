"""A rolling review of possible requests in saved messages, with evidence."""

from datetime import UTC, datetime, timedelta
from typing import Literal, get_args

from .agenda import source_status
from .archive import VISIBLE_RECORD
from .attention import CLOSED, RECENT_MESSAGE_IDS, message_bounds, message_evidence
from .calendar_time import instant
from .common import Problem, safe_url

ReviewSource = Literal["all", "lms", "time", "mail", "telegram"]
_SOURCES = get_args(ReviewSource)[1:]
_SKIP = CLOSED | {"own", "failed"}
_SQL = f"""SELECT r.id,r.source,r.kind,r.state,r.title,r.author,r.channel,
              r.published,r.url,substr(r.body,1,1600) excerpt
           FROM records r WHERE r.id IN ({RECENT_MESSAGE_IDS}) AND {VISIBLE_RECORD}"""


def review_messages(archive, hours=72, source="all", offset=0, limit=15, *, at=None):
    """Return a newest-first page and counts for switching sources in this window."""
    if (
        source not in get_args(ReviewSource)
        or type(hours) is not int
        or not 1 <= hours <= 336
        or type(offset) is not int
        or not 0 <= offset < 2**31
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise Problem("Invalid message review filters")
    now = (at or datetime.now(UTC)).astimezone(UTC)
    start = now - timedelta(hours=hours)
    counts = dict.fromkeys(_SOURCES, 0)
    candidates = []
    sources = source_status(archive.db, now, counts)
    # Counts for other sources and unseen pages must age out too. The UI can
    # reuse its normal snapshot tick instead of rescanning every few seconds.
    next_change = min(
        (
            instant(status["last_success"]).astimezone(UTC) + timedelta(days=1)
            for status in sources.values()
            if status["freshness"] == "fresh"
        ),
        default=None,
    )
    for row in archive.db.execute(_SQL, message_bounds(start, now)):
        key = row["source"]
        if key not in counts or row["state"].strip().casefold() in _SKIP:
            continue
        published = instant(row["published"])
        if not published or published < start:
            continue
        evidence = message_evidence(row)
        if not evidence:
            continue
        stamp = published.astimezone(UTC)
        if stamp > now:
            if next_change is None or stamp < next_change:
                next_change = stamp
            continue
        expires = stamp + timedelta(hours=hours)
        if next_change is None or expires < next_change:
            next_change = expires
        counts[key] += 1
        if source in ("all", key):
            candidates.append((published, row["id"], row, evidence))

    candidates.sort(reverse=True)
    total = len(candidates)
    items = []
    for published, record_id, row, (field, cue, excerpt) in candidates[
        offset : offset + limit
    ]:
        items.append(
            {
                "id": record_id,
                "source": row["source"],
                "kind": row["kind"],
                "title": row["title"],
                "channel": row["channel"],
                "author": row["author"],
                "published": row["published"],
                "instant_utc": published.astimezone(UTC).isoformat(),
                "url": safe_url(row["url"]),
                "excerpt": excerpt,
                "match_field": field,
                "cue": cue,
            }
        )
    return {
        "hours": hours,
        "source": source,
        "total": total,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < total else None,
        "source_counts": counts,
        "sources": sources,
        "next_change_at": next_change.isoformat() if next_change else None,
        "items": items,
    }
