"""Publish a complete window of dates independently of archived iCal documents."""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from ..common import Problem
from .calendar_checks import INVALID

ZONE = ZoneInfo("Europe/Moscow")
# Versioned so an old digest can't skip the first repair of stale dates.
FORMAT = "agenda-1"


@dataclass(frozen=True)
class Occurrence:
    key: str
    kind: str
    title: str
    body: str
    url: str
    due: str
    state: str

    def version(self, calendar):
        fields = (calendar, self.title, self.body, self.url, self.due, self.state)
        return hashlib.sha256("\0".join(fields).encode()).hexdigest()


def _day(value):
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return (when.astimezone(ZONE) if when.tzinfo else when).date()


def publish(
    scan, scope, calendar, dates, first, until, *, resource=None, complete=True
):
    """Update generated agenda rows together. Keep the archived masters intact.

    Shared web calendars supply a date range directly. iCal feeds (and individual
    CalDAV resources) each generate a separate, complete set of occurrences.
    Never equate two records just because they have the same title or time.
    """
    prefix = f"occurrence/{resource}/" if resource is not None else ""
    existing = {
        row["key"]: row
        for row in scan.db.execute(
            """SELECT id,key,due,state,version,kind FROM records WHERE source='yandex' AND scope=?
               AND kind IN ('event','calendar task') AND key GLOB ?""",
            (scope, prefix + "*"),
        )
        if prefix
        or (row["kind"] == "event" and not row["key"].startswith("occurrence/"))
    }
    # Reconciliation must never run until all remote pages and recurrence
    # expansion have finished. No network or file reads under the writer lock.
    current = {}
    for item in dates:
        if item.key in current and current[item.key] != item:
            raise Problem(INVALID)
        current[item.key] = item
    changes = []
    unchanged = []
    for key, item in current.items():
        version = item.version(calendar)
        old = existing.pop(key, None)
        if old is not None:
            if old["version"] == version and old["state"] == item.state:
                if not scan.new_only:
                    unchanged.append(old["id"])
                continue
            if scan.new_only and (day := _day(old["due"])) and day < first:
                continue
        changes.append((item, version))

    # Missing dates remain readable by archive ID, with no active meeting
    # action. Full imports use the ordinary scope cleanup after all resources.
    retired = []
    if scan.new_only and complete:
        retired = [
            (row["id"],)
            for row in existing.values()
            if row["state"] != "archived"
            and (day := _day(row["due"])) is not None
            and first <= day < until
        ]
    scan.retain(scope, *unchanged)
    if not (changes or retired):
        return
    with scan.db:
        scan.db.execute("BEGIN IMMEDIATE")
        for item, version in changes:
            scan.put(
                scope,
                item.key,
                item.kind,
                item.title,
                item.body,
                item.url,
                channel=calendar,
                due=item.due,
                state=item.state,
                version=version,
                agenda=True,
            )
        scan.db.executemany("UPDATE records SET state='archived' WHERE id=?", retired)


def missing_resources(scan, scope, current, first, until):
    """A complete CalDAV REPORT can omit a deleted resource entirely.

    Drop its digest as well, so an unchanged, reinstated file generates
    active dates again. Leave the source records for the history pass.
    """
    prefix = f"ics/{scope}/"
    lost = [
        (key,)
        for (key,) in scan.db.execute(
            "SELECT scope FROM new_entry_cursors WHERE source='yandex' AND scope GLOB ?",
            (prefix + "*",),
        )
        if key.removeprefix(prefix) not in current
    ]
    retired = [
        (record_id,)
        for record_id, key, due in scan.db.execute(
            """SELECT id,key,due FROM records WHERE source='yandex' AND scope=?
               AND kind IN ('event','calendar task') AND key GLOB 'occurrence/*'
               AND state!='archived'""",
            (scope,),
        )
        if key.split("/", 2)[1] not in current
        and (day := _day(due)) is not None
        and first <= day < until
    ]
    if lost or retired:
        with scan.db:
            scan.db.execute("BEGIN IMMEDIATE")
            scan.db.executemany(
                "UPDATE records SET state='archived' WHERE id=?", retired
            )
            scan.db.executemany(
                "DELETE FROM new_entry_cursors WHERE source='yandex' AND scope=?", lost
            )
