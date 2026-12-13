"""Preserve handbook resources referenced by the archived article text."""

import hashlib
import time
from collections import defaultdict
from pathlib import PurePosixPath

from .archive import Scan
from .common import Problem, now, reason
from .extract import CACHED_EXTRACTION, extraction_bytes, native_text, reuse_on_sync
from .file_io import download_batch, download_file, public_file_refusal
from .library import original_path, save_original
from .progress import track
from .sources.handlog_model import (
    BASE,
    READER,
    RESOURCE,
    RESOURCE_MATCH,
    SCOPE,
    resources,
)
from .sync_modes import known


def download(url):
    if not RESOURCE.fullmatch(url):
        raise Problem("Unexpected handbook resource URL")
    url = url.replace(BASE + "/", READER + "/", 1)
    return download_file(url, "Handbook")


def filename(label, data):
    if PurePosixPath(label).suffix:
        return label
    for signature, suffix in (
        (b"%PDF-", ".pdf"),
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"\xff\xd8\xff", ".jpg"),
        (b"GIF8", ".gif"),
    ):
        if data.startswith(signature):
            return label + suffix
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return label + ".webp"
    return label


def backfill(archive, *, limit=None):
    """Retry missing files without resetting sync status. Caller holds the handlog lock.

    limit counts distinct missing URLs attempted, including failures. Each article
    link gets its own record. Previously failed URLs are attempted after new ones.
    """
    scan = Scan(archive, "handlog")
    scan.tag = now() + "-" + scan.tag
    return _preserve(scan, limit=limit, current=False)


def preserve_current(scan, *, force=False):
    return _preserve(scan, limit=None, current=True, force=force)


@download_batch()
def _preserve(scan, *, limit, current, force=False):
    archive = scan.archive
    content = getattr(scan, "content", None)
    if getattr(scan, "new_only", False):
        # A previous import may have saved an article before saving its files.
        articles = scan.db.execute(
            """SELECT r.key,r.channel,r.title,r.body FROM idx CROSS JOIN records r ON r.id=idx.rowid
               WHERE idx MATCH ? AND r.source='handlog' AND r.scope=?
                 AND r.kind='handbook article' ORDER BY r.key""",
            (RESOURCE_MATCH, SCOPE),
        )
    else:
        articles = scan.db.execute(
            """SELECT key,channel,title,body FROM records WHERE source='handlog'
            AND scope=? AND kind='handbook article' AND (?=0 OR seen=?) ORDER BY key""",
            (SCOPE, current, scan.tag),
        )
    groups = defaultdict(list)
    article_keys = set()
    referenced_keys = set()
    for article in articles:
        article_keys.add(article["key"])
        for url, label in resources(article["body"]).items():
            digest = hashlib.sha256(url.encode()).hexdigest()
            key = article["key"] + "/file/" + digest
            channel = article["channel"] + " / " + article["title"]
            groups[url].append((article["key"], key, channel, label))
            referenced_keys.add(key)
    prior = {
        row["key"]: row
        for row in scan.db.execute(
            f"""SELECT id,key,kind,{CACHED_EXTRACTION},seen,parent,title,url,version,channel FROM records
            WHERE source='handlog' AND scope=? AND kind IN ('attachment','archived attachment')""",
            (SCOPE,),
        )
    }
    if not current:
        # A newer article reader may omit a link whose file row is still archived.
        for key, row in prior.items():
            url, parent = row["url"], row["parent"]
            if (
                row["kind"] == "archived attachment"
                or key in referenced_keys
                or parent not in article_keys
                or not RESOURCE.fullmatch(url)
            ):
                continue
            digest = hashlib.sha256(url.encode()).hexdigest()
            if row["version"] == digest and key == parent + "/file/" + digest:
                groups[url].append((parent, key, row["channel"], row["title"]))

    def retry_order(item):
        failures = [
            prior[key]["seen"]
            for _, key, _, _ in item[1]
            if key in prior and prior[key]["coverage"] == "unavailable"
        ]
        return (bool(failures), min(failures, default=""), item[0])

    counts = {
        "discovered": sum(map(len, groups.values())),
        "saved": 0,
        "existing": 0,
        "failed": 0,
        "pending": 0,
    }
    # Version is the URL digest. A refusal applies across all of its article links.
    retries = {
        row["version"]: row
        for row in scan.db.execute("SELECT * FROM handlog_file_retries")
    }
    counts["unavailable"] = 0
    attempts = 0
    for url, items in track("links", sorted(groups.items(), key=retry_order)):
        # No per-file SQL or filesystem probes for a fully known URL group.
        # If any link is new we still need its siblings to reuse local bytes.
        if scan.new_only and all(
            key in prior
            and prior[key]["kind"] == "attachment"
            and prior[key]["coverage"] not in ("pending", "unavailable")
            for _, key, _, _ in items
        ):
            counts["existing"] += len(items)
            continue
        version = hashlib.sha256(url.encode()).hexdigest()
        source_path = None
        missing = []
        for parent, key, channel, label in items:
            path = original_path(archive, "handlog", SCOPE, key, version)
            if path is not None:
                source_path = path
            previous = prior.get(key)
            if current and previous and previous["kind"] == "archived attachment":
                # The same URL is listed again. Restore its original record ID
                # even if a cached extraction is reused or an upgrade fails.
                scan.db.execute(
                    """UPDATE records SET kind='attachment',seen=?,channel=?
                       WHERE source='handlog' AND scope=? AND key=? AND version=?""",
                    (scan.tag, channel, SCOPE, key, version),
                )
            reusable = previous and (
                reuse_on_sync(previous, previous["title"], content)
                if content
                else previous["coverage"] != "unavailable"
            )
            if known(scan, SCOPE, key) or (path is not None and reusable):
                if current and not scan.new_only and previous:
                    if previous["channel"] != channel:
                        scan.db.execute(
                            "UPDATE records SET channel=? WHERE id=?",
                            (channel, previous["id"]),
                        )
                    scan.retain(SCOPE, previous["id"])
                counts["existing"] += 1
            else:
                missing.append((parent, key, channel, label))
        if not missing:
            continue
        if limit is not None and attempts >= limit:
            counts["pending"] += len(missing)
            continue
        retry = retries.get(version)
        cooling_down = (
            current
            and not force
            and source_path is None
            and retry
            and retry["retry_after"] > time.time()
        )
        if cooling_down:
            # A history pass still needs to mark the link seen for reconciliation.
            code = retry["code"]
            detail = f"Handbook file unavailable (HTTP {code})."
        else:
            attempts += 1
            detail = None
            code = None
            try:
                data = extraction_bytes(source_path) if source_path else download(url)
            except (OSError, Problem, ValueError) as exc:
                detail = reason(exc)
                # A dead external PDF is not a failure of the mirror or CU sign-in.
                if code := public_file_refusal(url, exc):
                    detail = f"Handbook file unavailable (HTTP {code})."
                    scan.db.execute(
                        "INSERT OR REPLACE INTO handlog_file_retries VALUES(?,?,?)",
                        (version, code, int(time.time()) + 86400),
                    )
            if retry and not code:
                scan.db.execute(
                    "DELETE FROM handlog_file_retries WHERE version=?", (version,)
                )
        if detail is not None:
            for parent, key, channel, label in missing:
                if (
                    cooling_down
                    and scan.new_only
                    and key in prior
                    and prior[key]["coverage"] == "unavailable"
                    and prior[key]["version"] == version
                ):
                    continue
                scan.put(
                    SCOPE,
                    key,
                    "attachment",
                    label,
                    detail,
                    url,
                    parent=parent,
                    channel=channel,
                    version=version,
                    coverage="unavailable",
                )
            if code:
                counts["unavailable"] += len(missing)
            if not current or not code:
                counts["failed"] += len(missing)
            continue
        extracted = None
        for parent, key, channel, label in missing:
            name = filename(label, data)
            save_original(
                archive, "handlog", SCOPE, key, version, name, data, channel=channel
            )
            if extracted is None:
                extracted = native_text(name, data, content)
            body, coverage = extracted
            scan.put(
                SCOPE,
                key,
                "attachment",
                name,
                body,
                url,
                parent=parent,
                channel=channel,
                version=version,
                coverage=coverage,
                state="parse:" + content if content else "",
            )
            counts["saved"] += 1
    return counts
