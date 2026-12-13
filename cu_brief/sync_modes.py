"""On-demand import options shared by the source and file readers."""

import json

PROFILES = ("text", "ocr", "all")


# A failed or pending download and a metadata-only assignment or email are unfinished work.
# Append-only sync may finish these records without revising successful history.
RETRYABLE_RECORD = """(
    (r.kind IN ('attachment','linked attachment') AND r.coverage IN ('unavailable','pending'))
    OR (r.kind IN ('assignment','email') AND r.coverage='partial')
    OR (r.kind='handbook article' AND (
        r.coverage='unavailable' OR (r.coverage='empty' AND EXISTS(
            SELECT 1 FROM issues i WHERE i.source='handlog' AND i.scope=r.key
        ))
    ))
)"""


def known(scan, scope, key):
    """Old and concurrent workers can use their original reconciliation mode."""
    return (
        getattr(scan, "new_only", False)
        and scan.db.execute(
            f"SELECT 1 FROM records r WHERE source=? AND scope=? AND key=? AND NOT {RETRYABLE_RECORD}",
            (scan.source, str(scope), str(key)),
        ).fetchone()
        is not None
    )


def known_keys(scan, scope, keys):
    """Check a page of candidate keys without walking a whole source or scope."""
    if not keys or not scan.new_only:
        return set()
    # Tiny deltas are cheaper as direct point lookups than JSON setup.
    if len(keys) <= 8:
        return {key for key in keys if known(scan, scope, key)}
    rows = scan.db.execute(
        f"""SELECT r.key FROM json_each(?) k CROSS JOIN records r
            ON r.source=? AND r.scope=? AND r.key=k.value
            WHERE NOT {RETRYABLE_RECORD}""",
        (json.dumps(list(keys)), scan.source, str(scope)),
    )
    return {row[0] for row in rows}


def pending_downloads(scan, scope, parent):
    return (
        scan.db.execute(
            """SELECT 1 FROM records WHERE source=? AND scope=? AND parent=?
           AND kind='attachment' AND coverage IN ('unavailable','pending') LIMIT 1""",
            (scan.source, scope, parent),
        ).fetchone()
        is not None
    )


def reuse_extraction(coverage, state, profile, *, legacy_native=False):
    """Keep complete text and equal/richer limited passes, including older archives."""
    if coverage == "text":
        return True
    if profile is None or coverage not in ("deferred", "partial"):
        return False
    previous = state.removeprefix("parse:").partition(":")[0]
    if previous not in PROFILES:
        return legacy_native and coverage == "partial" and profile != "all"
    return PROFILES.index(previous) >= PROFILES.index(profile) and profile != "all"
