"""Preserve direct links to public university files in archived source records."""

import hashlib
import re
from collections import defaultdict
from pathlib import PurePosixPath
from time import time
from urllib.parse import unquote, urlsplit

from .archive import TIME_MEMBER_RECORD, Scan
from .common import Problem, now, reason
from .extract import CACHED_EXTRACTION, extraction_bytes, native_text, reuse_on_sync
from .file_io import download_batch, download_file, public_file_refusal
from .library import original_path, save_original
from .progress import track
from .sync_modes import known

HOST = "static.centraluniversity.ru"
PREFIX = "https://" + HOST + "/"
URLS = re.compile(
    r"""(?<![\w/=?&%])https://static\.centraluniversity\.ru/[^\s<>"'\[\]{}|]+""",
    re.IGNORECASE,
)
KINDS = {
    "time": ("message", "reply"),
    "mail": ("email",),
    "lms": (
        "assignment",
        "comment",
        "course",
        "course information",
        "lesson",
        "material",
        "theme",
    ),
}
EXTENSIONS = {
    "pdf",
    "doc",
    "docx",
    "ppt",
    "pptx",
    "xls",
    "xlsx",
    "odt",
    "ods",
    "odp",
    "rtf",
    "txt",
    "csv",
    "tsv",
    "md",
    "ipynb",
    "zip",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "gif",
    "svg",
    "mp3",
    "mp4",
    "webm",
}
LINK_KIND = "linked attachment"


def allowed(url):
    try:
        parts = urlsplit(url)
        path = unquote(parts.path)
        return (
            parts.scheme == "https"
            and parts.netloc.lower() == HOST
            and not parts.query
            and not parts.fragment
            and not any(ord(c) < 32 or c in "\\?#" for c in path)
            and ".." not in path.split("/")
            and PurePosixPath(path).suffix.lower()[1:] in EXTENSIONS
        )
    except ValueError:
        return False


def links(body):
    result = {}
    for match in URLS.finditer(body):
        url = match[0].rstrip(".,;:!…")
        # Markdown surrounds targets with parentheses; parentheses inside filenames are valid.
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1]
        if allowed(url):
            url = PREFIX + url.split("/", 3)[3]
            result[url] = PurePosixPath(unquote(urlsplit(url).path)).name
    return result


def download(url):
    if not allowed(url):
        raise Problem("Unexpected university file URL")
    return download_file(url, "University")


def _unavailable(scan, pending, url, version, detail, *, code=None, deferred=False):
    """Keep distinct citations when many source records link to one public file."""
    for scope, key, parent, channel, published, name in pending:
        if (
            deferred
            and scan.new_only
            and scan.db.execute(
                """SELECT 1 FROM records WHERE source=? AND scope=? AND key=?
               AND version=? AND coverage='unavailable'""",
                (scan.source, scope, key, version),
            ).fetchone()
        ):
            continue
        scan.put(
            scope,
            key,
            LINK_KIND,
            name,
            f"University file unavailable (HTTP {code})." if code else detail,
            url,
            parent=parent,
            channel=channel,
            published=published,
            version=version,
            coverage="unavailable",
            state=f"http:{code}" if code else now(),
        )


@download_batch()
def sync_links(
    archive, source, limit=None, *, content=None, new_only=False, force=False
):
    """Refresh all direct-file relationships for one source under its links lock; limit counts URL attempts."""
    if source not in KINDS:
        raise ValueError("Unsupported source for linked university files")
    scan = Scan(archive, source)
    scan.new_only = new_only
    scan.content = content
    kinds = KINDS[source]
    refs = defaultdict(list)
    # Start with host hits in the body index, then check the exact prefix and URL.
    host_phrase = 'body : "' + HOST.replace(".", " ") + '"'
    for row in archive.db.execute(
        f"""SELECT r.scope,r.key,r.channel,r.published,r.body FROM idx
        CROSS JOIN records r ON r.id=idx.rowid WHERE idx MATCH ? AND r.source=?
        AND {TIME_MEMBER_RECORD} AND r.kind IN ({",".join("?" for _ in kinds)}) AND r.body LIKE ? ORDER BY r.id""",
        (host_phrase, source, *kinds, "%" + PREFIX + "%"),
    ):
        for url, name in links(row["body"]).items():
            digest = hashlib.sha256((row["key"] + "\0" + url).encode()).hexdigest()
            refs[url].append(
                (
                    row["scope"],
                    "linked-file/" + digest,
                    row["key"],
                    row["channel"],
                    row["published"],
                    name,
                )
            )
    counts = {
        "discovered": sum(map(len, refs.values())),
        "saved": 0,
        "existing": 0,
        "failed": 0,
        "unavailable": 0,
        "pending": 0,
    }
    # A source can have hundreds of thousands of messages and just a few
    # linked files. Let SQLite use the kind index for these lookups and cleanup.
    # Unary + on source retains the exact filter without selecting its wide index.
    failures = dict(
        archive.db.execute(
            f"""SELECT r.url,max(r.state) FROM records r
                WHERE +r.source=? AND r.kind=? AND r.coverage='unavailable'
                AND {TIME_MEMBER_RECORD} GROUP BY r.url""",
            (source, LINK_KIND),
        )
    )
    retries = {
        row["version"]: row
        for row in archive.db.execute(
            "SELECT version,code,retry_after FROM linked_file_retries WHERE source=?",
            (source,),
        )
    }
    attempts = 0
    ordered = sorted(refs, key=lambda u: (u in failures, failures.get(u, ""), u))
    for url in track("links", ordered):
        group = refs[url]
        version = hashlib.sha256(url.encode()).hexdigest()
        pending = []
        path = None
        for scope, key, parent, channel, published, name in group:
            if known(scan, scope, key):
                counts["existing"] += 1
                continue
            saved = original_path(archive, source, scope, key, version)
            if saved is not None:
                path = saved
                if content:
                    prior = archive.db.execute(
                        f"SELECT {CACHED_EXTRACTION} FROM records WHERE source=? AND scope=? AND key=? AND version=?",
                        (source, scope, key, version),
                    ).fetchone()
                    if not prior or not reuse_on_sync(prior, name, content):
                        pending.append((scope, key, parent, channel, published, name))
                        continue
                updated = archive.db.execute(
                    """UPDATE records SET seen=?,channel=?,published=?
                    WHERE source=? AND scope=? AND key=? AND version=? AND kind=? AND coverage NOT IN ('unavailable','pending')""",
                    (
                        scan.tag,
                        channel,
                        published,
                        source,
                        scope,
                        key,
                        version,
                        LINK_KIND,
                    ),
                )
                if updated.rowcount:
                    counts["existing"] += 1
                    continue
            pending.append((scope, key, parent, channel, published, name))
        if not pending:
            continue
        retry = retries.get(version)
        if path is None and not force and retry and retry["retry_after"] > time():
            _unavailable(
                scan, pending, url, version, "", code=retry["code"], deferred=True
            )
            counts["unavailable"] += len(pending)
            continue
        if limit is not None and attempts >= limit:
            for scope, key, parent, channel, published, name in pending:
                touched = archive.db.execute(
                    "UPDATE records SET seen=? WHERE source=? AND scope=? AND key=? AND kind=?",
                    (scan.tag, source, scope, key, LINK_KIND),
                )
                if not touched.rowcount:
                    scan.put(
                        scope,
                        key,
                        LINK_KIND,
                        name,
                        "",
                        url,
                        parent=parent,
                        channel=channel,
                        published=published,
                        version=version,
                        coverage="pending",
                    )
            counts["pending"] += len(pending)
            continue
        attempts += 1
        try:
            data = extraction_bytes(path) if path else download(url)
        except (OSError, Problem, ValueError) as exc:
            code = public_file_refusal(url, exc)
            if code:
                archive.db.execute(
                    "INSERT OR REPLACE INTO linked_file_retries VALUES(?,?,?,?)",
                    (source, version, code, int(time()) + 86400),
                )
            elif retry:
                archive.db.execute(
                    "DELETE FROM linked_file_retries WHERE source=? AND version=?",
                    (source, version),
                )
            _unavailable(scan, pending, url, version, reason(exc), code=code)
            counts["unavailable" if code else "failed"] += len(pending)
            continue
        extracted = None
        for scope, key, parent, channel, published, name in pending:
            save_original(
                archive, source, scope, key, version, name, data, channel=channel
            )
            if extracted is None:
                extracted = (
                    native_text(name, data, content)
                    if content
                    else native_text(name, data)
                )
            body, coverage = extracted
            scan.put(
                scope,
                key,
                LINK_KIND,
                name,
                body,
                url,
                parent=parent,
                channel=channel,
                published=published,
                version=version,
                coverage=coverage,
                state="parse:" + content if content else "",
            )
            counts["saved"] += 1
    if not new_only:
        archive.db.execute(
            f"DELETE FROM records AS r WHERE +r.source=? AND kind=? AND seen!=? AND {TIME_MEMBER_RECORD}",
            (source, LINK_KIND, scan.tag),
        )
    if retries or counts["unavailable"]:
        archive.db.execute(
            f"""DELETE FROM linked_file_retries WHERE source=? AND version NOT IN (
                SELECT r.version FROM records r WHERE +r.source=? AND r.kind=?
                AND r.coverage='unavailable' AND {TIME_MEMBER_RECORD})""",
            (source, source, LINK_KIND),
        )
    if not counts["failed"] and not counts["pending"]:
        # An append-only pass may have repaired the last missing link. Keep
        # unrelated scope errors and gaps the current pass could not verify.
        archive.db.execute(
            f"""DELETE FROM issues WHERE source=? AND scope='linked files'
                AND NOT EXISTS (SELECT 1 FROM records r WHERE +r.source=? AND r.kind=?
                  AND r.coverage IN ('unavailable','pending') AND {TIME_MEMBER_RECORD}
                  AND r.coverage NOT IN ('text','directory')
                  AND NOT EXISTS (SELECT 1 FROM linked_file_retries f
                                  WHERE f.source=r.source AND f.version=r.version))""",
            (source, source, LINK_KIND),
        )
    return counts
