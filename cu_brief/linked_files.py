"""Preserve direct links to public university files in archived source records."""

import hashlib
import re
from collections import defaultdict
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .archive import Scan, TIME_MEMBER_RECORD
from .common import Problem, checked, now, reason, session
from .extract import read_response
from .sync_modes import known, reuse_extraction
from .handlog_files import native_text
from .library import original_path, save_original

HOST = "static.centraluniversity.ru"
PREFIX = "https://" + HOST + "/"
URLS = re.compile(
    r"""(?<![\w/=?&%])https://static\.centraluniversity\.ru/[^\s<>"'\[\]{}|]+""", re.I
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
EXTENSIONS = set(
    "pdf doc docx ppt pptx xls xlsx odt ods odp rtf txt csv tsv md ipynb zip png jpg jpeg webp gif svg mp3 mp4 webm".split()
)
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
    with (
        session() as client,
        client.get(
            url, stream=True, allow_redirects=False, timeout=(10, 40)
        ) as response,
    ):
        checked(response)
        mime = response.headers.get("Content-Type", "").partition(";")[0].lower()
        if mime in ("text/html", "application/xhtml+xml"):
            raise Problem("University returned an HTML page for a file")
        data = read_response(response)
        if not data or data[:512].lstrip().lower().startswith(
            (b"<!doctype html", b"<html")
        ):
            raise Problem("University returned an empty file or an HTML page")
        return data


def sync_links(archive, source, limit=None, *, content=None, new_only=False):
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
    counts = dict(
        discovered=sum(map(len, refs.values())),
        saved=0,
        existing=0,
        failed=0,
        pending=0,
    )
    failures = dict(
        archive.db.execute(
            "SELECT url,max(state) FROM records WHERE source=? AND kind=? AND coverage='unavailable' GROUP BY url",
            (source, LINK_KIND),
        )
    )
    attempts = 0
    for url in sorted(refs, key=lambda u: (u in failures, failures.get(u, ""), u)):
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
                        "SELECT coverage,state FROM records WHERE source=? AND scope=? AND key=? AND version=?",
                        (source, scope, key, version),
                    ).fetchone()
                    if not prior or not reuse_extraction(*prior, content):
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
            data = path.read_bytes() if path else download(url)
        except Exception as exc:
            detail = reason(exc)
            for scope, key, parent, channel, published, name in pending:
                scan.put(
                    scope,
                    key,
                    LINK_KIND,
                    name,
                    detail,
                    url,
                    parent=parent,
                    channel=channel,
                    published=published,
                    version=version,
                    coverage="unavailable",
                    state=now(),
                )
            counts["failed"] += len(pending)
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
            f"DELETE FROM records AS r WHERE source=? AND kind=? AND seen!=? AND {TIME_MEMBER_RECORD}",
            (source, LINK_KIND, scan.tag),
        )
    return counts
