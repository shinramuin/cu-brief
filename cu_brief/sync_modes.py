"""On-demand import options shared by the source and file readers."""

PROFILES = ("text", "ocr", "all")


def known(scan, scope, key):
    """Old and concurrent workers can use their original reconciliation mode."""
    return (
        getattr(scan, "new_only", False)
        and scan.db.execute(
            "SELECT 1 FROM records WHERE source=? AND scope=? AND key=?",
            (scan.source, str(scope), str(key)),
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
