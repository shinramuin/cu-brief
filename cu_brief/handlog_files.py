"""Preserve handbook resources referenced by the archived article text."""

import hashlib
import re
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .archive import Scan
from .common import Problem, now, reason
from .extract import extraction_bytes, native_text
from .file_io import download_file
from .library import original_path, save_original
from .sources.handlog_model import BASE, READER, SCOPE, UUID
from .sync_modes import known, reuse_extraction

# A handbook article is also a link directory. Only fetch known file routes.
_RESOURCE = re.compile(
    rf"https://(?:(?:note\.)?cuhandlog\.ru/attachments/{UUID}"
    r"|static\.centraluniversity\.ru/[^\s<>()?#]+?\.pdf)"
    r"(?=$|[\s)\]>])",
    re.IGNORECASE,
)


def resources(body):
    links = {}
    for line in body.splitlines():
        for match in _RESOURCE.finditer(line):
            # Keep the original URL identity so existing saved blobs and links still match.
            url = match[0].replace(READER + "/", BASE + "/", 1)
            filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
            prefix = line[: match.start()].rstrip(" (")
            if "📎" in prefix:
                label = prefix.rsplit("📎", 1)[-1].strip()
                if label:
                    filename = PurePosixPath(label.replace("\\", "/")).name
            links.setdefault(url, filename)
    return links


def download(url):
    if not _RESOURCE.fullmatch(url):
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


def preserve_current(scan):
    return _preserve(scan, limit=None, current=True)


def _preserve(scan, *, limit, current):
    archive = scan.archive
    content = getattr(scan, "content", None)
    if getattr(scan, "new_only", False):
        # A previous import may have saved an article before saving its files.
        articles = scan.db.execute(
            """SELECT r.key,r.channel,r.title,r.body FROM idx CROSS JOIN records r ON r.id=idx.rowid
               WHERE idx MATCH 'body : ("cuhandlog ru attachments" OR "static centraluniversity ru")'
                 AND r.source='handlog' AND r.scope=? AND r.kind='handbook article' ORDER BY r.key""",
            (SCOPE,),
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
            """SELECT key,coverage,state,seen,parent,title,url,version,channel FROM records
            WHERE source='handlog' AND scope=? AND kind='attachment'""",
            (SCOPE,),
        )
    }
    if not current:
        # A newer article reader may omit a link whose file row is still archived.
        for key, row in prior.items():
            url, parent = row["url"], row["parent"]
            if (
                key in referenced_keys
                or parent not in article_keys
                or not _RESOURCE.fullmatch(url)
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
    attempts = 0
    for url, items in sorted(groups.items(), key=retry_order):
        version = hashlib.sha256(url.encode()).hexdigest()
        source_path = None
        missing = []
        for parent, key, channel, label in items:
            path = original_path(archive, "handlog", SCOPE, key, version)
            if path is not None:
                source_path = path
            previous = prior.get(key)
            reusable = previous and (
                reuse_extraction(previous["coverage"], previous["state"], content)
                if content
                else previous["coverage"] != "unavailable"
            )
            if known(scan, SCOPE, key) or (path is not None and reusable):
                if current and not getattr(scan, "new_only", False):
                    scan.db.execute(
                        "UPDATE records SET seen=?,channel=? WHERE source='handlog' AND scope=? AND key=?",
                        (scan.tag, channel, SCOPE, key),
                    )
                counts["existing"] += 1
            else:
                missing.append((parent, key, channel, label))
        if not missing:
            continue
        if limit is not None and attempts >= limit:
            counts["pending"] += len(missing)
            continue
        attempts += 1
        try:
            data = extraction_bytes(source_path) if source_path else download(url)
        except (OSError, Problem, ValueError) as exc:
            detail = reason(exc)
            for parent, key, channel, label in missing:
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
