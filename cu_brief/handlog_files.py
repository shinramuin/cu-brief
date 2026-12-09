"""Preserve handbook resources referenced by the archived article text."""

import hashlib
import io
import re
import zipfile
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from pypdf import PdfReader

from .archive import Scan
from .common import Problem, checked, now, reason, session

from .extract import extract, max_bytes, office, read_response
from .sync_modes import known, reuse_extraction
from .library import original_path, save_original
from .sources.handlog import BASE, READER, SCOPE, UUID

# A handbook article is also a link directory. Only fetch known file routes.
_RESOURCE = re.compile(
    rf"https://(?:(?:note\.)?cuhandlog\.ru/attachments/{UUID}"
    r"|static\.centraluniversity\.ru/[^\s<>()?#]+?\.pdf)"
    r"(?=$|[\s)\]>])",
    re.I,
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
    with (
        session() as client,
        client.get(
            url, stream=True, allow_redirects=False, timeout=(10, 40)
        ) as response,
    ):
        checked(response)
        mime = response.headers.get("Content-Type", "").partition(";")[0].lower()
        if mime in ("text/html", "application/xhtml+xml"):
            raise Problem("Handbook returned an HTML page for a file")
        data = read_response(response)
        if not data or data[:512].lstrip().lower().startswith(
            (b"<!doctype html", b"<html")
        ):
            raise Problem("Handbook returned an empty file or an HTML page")
        return data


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


def native_text(name, data, profile=None):
    """Use the selected decoders, or the original handbook reader for legacy calls."""
    ext = PurePosixPath(name).suffix.lower()
    try:
        if profile:
            return extract(name, data, profile=profile)
        if data.startswith(b"%PDF-"):
            pages = [
                (page.extract_text() or "").strip()
                for page in PdfReader(io.BytesIO(data)).pages
            ]
            if any(pages):
                return "\n".join(pages), "text" if all(pages) else "partial"
        elif ext in {".docx", ".xlsx"}:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(member.file_size for member in archive.infolist()) > max_bytes():
                    raise Problem("Archive exceeds extraction limit")
                body = office(archive, ext[1:])
                if body.strip():
                    has_media = any(
                        "/media/" in member.filename
                        or "/embeddings/" in member.filename
                        for member in archive.infolist()
                    )
                    return body, "partial" if has_media else "text"
    except Exception as exc:
        return reason(exc), "unparsed"
    return "", "original"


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
    for article in articles:
        for url, label in resources(article["body"]).items():
            digest = hashlib.sha256(url.encode()).hexdigest()
            key = article["key"] + "/file/" + digest
            channel = article["channel"] + " / " + article["title"]
            groups[url].append((article["key"], key, channel, label))
    prior = {
        row["key"]: row
        for row in scan.db.execute(
            "SELECT key,coverage,state,seen FROM records WHERE source='handlog' AND scope=? AND kind='attachment'",
            (SCOPE,),
        )
    }

    def retry_order(item):
        failures = [
            prior[key]["seen"]
            for _, key, _, _ in item[1]
            if key in prior and prior[key]["coverage"] == "unavailable"
        ]
        return (bool(failures), min(failures, default=""), item[0])

    counts = dict(
        discovered=sum(map(len, groups.values())),
        saved=0,
        existing=0,
        failed=0,
        pending=0,
    )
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
            data = source_path.read_bytes() if source_path else download(url)
        except Exception as exc:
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
