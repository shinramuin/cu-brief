"""Revisit file gaps after an extractor becomes available, without rereading chat history."""

import hashlib
import sqlite3
import time
from email import policy
from email.parser import BytesParser
from functools import lru_cache

from .archive import FILE_KINDS, TIME_MEMBER_RECORD
from .auth import credentials
from .common import TIME, Api, Problem, clean, reason
from .extract import (
    extract_original,
    extraction_mime,
    extraction_state,
)
from .file_io import download_batch, read_response
from .library import DiskReserve, original_path, save_original
from .sources import lms
from .yandex_web import BASE, bootstrap


def loader(source):
    cred = credentials(source)
    base = {"time": TIME, "mail": BASE["mail"]}.get(source, cred.get("base"))
    api = Api(base, cred)
    if source == "mail":
        try:
            config, docs = bootstrap(api)
            prefix = next(
                d["api"]["message-source"]
                for d in docs
                if isinstance(d.get("api"), dict) and d["api"].get("message-source")
            )
        except BaseException:
            api.http.close()
            raise

        @lru_cache(maxsize=1)
        def original(mid):
            path = f"{prefix}/{config['uid']}/{mid}/yandex_email.eml"
            return BytesParser(policy=policy.default).parsebytes(
                read_response(api.request("GET", path, stream=True))
            )

        def get(row):
            part = list(original(row["parent"]).walk())[
                int(row["key"].rsplit("/", 1)[1])
            ]
            data = part.get_payload(decode=True) or b""
            if hashlib.sha256(data).hexdigest() != row["version"]:
                raise Problem("Mail attachment changed. Sync mail again")
            return data, part.get_content_type()
    elif source == "lms":

        @lru_cache(maxsize=8)
        def objects(scope, parent):
            if scope.startswith("task/"):
                task = scope.split("/")[1]
                if parent == "task":
                    return api.json(lms.ROOT + "/tasks/" + task)
                return list(lms.listing(api, "/tasks/" + task + "/comments"))
            _, lid, _ = parent.split("/")
            return list(lms.listing(api, f"/longreads/{lid}/materials"))

        def get(row):
            target = row["key"].rsplit("/", 1)[-1]
            for f in lms.files(objects(row["scope"], row["parent"])):
                if (
                    hashlib.sha256(f["filename"].encode()).hexdigest()[:32] != target
                    or str(f["version"]) != row["version"]
                ):
                    continue
                return lms.file_response(api, f), ""
            raise Problem("Source file has moved. Sync this source again")
    else:

        def get(row):
            fid = row["key"].rsplit("/", 1)[-1]
            info = api.json(f"/api/v4/files/{fid}/info")
            if row["version"] and str(info.get("update_at", fid)) != row["version"]:
                raise Problem("Time file changed. Sync Time again")
            return api.request("GET", f"/api/v4/files/{fid}", stream=True), info.get(
                "mime_type"
            ) or ""

    return api, get


def record_saved_original(archive, row, mime):
    """Make a successful backfill eligible for offline extraction."""
    coverage = row["coverage"]
    state = row["state"]
    if coverage in ("pending", "unavailable"):
        coverage = "original"
    if (
        mime
        and not extraction_mime(state)
        and coverage in ("original", "unparsed", "deferred")
    ):
        profile = state.split(":")[1] if state.startswith("parse:") else "all"
        state = extraction_state(profile, mime)
    if coverage != row["coverage"] or state != row["state"]:
        updated = archive.db.execute(
            """UPDATE records SET coverage=?,state=? WHERE id=? AND version=? AND coverage=? AND state=?""",
            (coverage, state, row["id"], row["version"], row["coverage"], row["state"]),
        )
        if updated.rowcount:
            archive.db.execute(
                """DELETE FROM issues WHERE source=? AND scope=?
                   AND EXISTS (SELECT 1 FROM records WHERE id=? AND version=?)""",
                (
                    row["source"],
                    f"{row['scope']}/file/{row['key']}",
                    row["id"],
                    row["version"],
                ),
            )
            return dict(row, coverage=coverage, state=state)
    return row


# Writable archives always have this partial index. Repeat its predicate so
# SQLite can use it, then narrow the manifest to native files, excluding links
# and retired versions. The later ID lookup rechecks membership before I/O.
_NATIVE_FILES = f"""r.source=? AND r.kind IN {FILE_KINDS}
    AND +r.kind='attachment' AND {TIME_MEMBER_RECORD}"""


@download_batch()
def retry(archive, sources):
    results = {}
    for source in sources:
        ids = [
            r[0]
            for r in archive.db.execute(
                f"""SELECT r.id FROM records r INDEXED BY by_file_version
                    WHERE {_NATIVE_FILES} AND r.coverage!='text' ORDER BY r.id""",
                (source,),
            )
        ]
        if not ids:
            continue
        api = fetch = None
        stop_downloads = False
        counts = {"checked": 0, "improved": 0, "failed": 0, "deferred": 0}
        try:
            for rid in ids:
                row = archive.db.execute(
                    f"SELECT * FROM records r WHERE id=? AND source=? AND coverage!='text' AND {TIME_MEMBER_RECORD}",
                    (rid, source),
                ).fetchone()
                if not row:
                    continue
                downloading = False
                try:
                    path = original_path(
                        archive, source, row["scope"], row["key"], row["version"]
                    )
                    mime = extraction_mime(row["state"])
                    if not path:
                        if stop_downloads:
                            counts["deferred"] += 1
                            continue
                        downloading = True
                        if fetch is None:
                            api, fetch = loader(source)
                        data, fetched_mime = fetch(row)
                        mime = fetched_mime or mime
                        path = save_original(
                            archive,
                            source,
                            row["scope"],
                            row["key"],
                            row["version"],
                            row["title"],
                            data,
                            channel=row["channel"],
                        )
                        downloading = False
                        row = record_saved_original(archive, row, mime)
                    text, status = extract_original(row["title"], path, mime)
                except sqlite3.Error:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate each third-party file reader
                    detail = reason(exc)
                    counts["failed"] += 1
                    counts["checked"] += 1
                    counts.setdefault("first_error", detail)
                    if downloading and (
                        fetch is None
                        or isinstance(exc, DiskReserve)
                        or "HTTP 401" in detail
                        or "session expired" in detail.lower()
                    ):
                        stop_downloads = True
                    continue
                counts["checked"] += 1
                if status == "text" or (
                    status == "partial"
                    and row["coverage"]
                    in ("unparsed", "unavailable", "pending", "original", "deferred")
                ):
                    cur = archive.db.execute(
                        """UPDATE records SET body=?,coverage=?,state=? WHERE id=? AND version=? AND coverage=? AND state=?""",
                        (
                            clean(text),
                            status,
                            extraction_state("all", mime),
                            rid,
                            row["version"],
                            row["coverage"],
                            row["state"],
                        ),
                    )
                    counts["improved"] += cur.rowcount
        finally:
            if api:
                api.http.close()
        results[source] = counts
    return results


def _telegram_reader():
    import asyncio

    from .sources import telegram

    cred = credentials("telegram")
    loop = asyncio.new_event_loop()
    app = None

    async def open_dialogs():
        nonlocal app
        app = telegram.client(cred)
        await app.connect()
        if not await app.is_user_authorized():
            raise Problem("Telegram session expired")
        return {
            str(d.id)
            async for d in app.iter_dialogs()
            if d.id in cred.get("chats", [])
            or cred.get("all_groups")
            and (d.is_channel or d.is_group)
        }

    async def disconnect():
        if app is not None:
            await app.disconnect()

    def close():
        try:
            loop.run_until_complete(disconnect())
        finally:
            loop.close()

    try:
        scopes = loop.run_until_complete(open_dialogs())
    except BaseException:
        close()
        raise

    async def fetch(row):
        if row["scope"] not in scopes:
            raise Problem("Chat is outside the connected selection")
        chat, mid = row["parent"].split("/")
        m = await app.get_messages(int(chat), ids=int(mid))
        if (
            not m
            or not m.file
            or str(getattr(m.document or m.photo, "id", "")) + str(m.file.size)
            != row["version"]
        ):
            raise Problem("Source file has moved. Sync this source again")
        return await telegram.media_bytes(app, m), m.file.mime_type

    return close, lambda row: loop.run_until_complete(fetch(row))


@download_batch()
def backfill(archive, sources, limit=None, progress=None):
    """Populate missing originals without re-decoding files or rereading whole chats."""
    if limit is not None and limit < 0:
        raise ValueError("limit must be nonnegative")
    archive.db.execute("""CREATE TABLE IF NOT EXISTS file_backfill_failures(
        record_id INTEGER, version TEXT, attempted INTEGER, PRIMARY KEY(record_id,version))""")
    results = {}
    attempted = 0
    disk_full = False
    for source in sources:
        totals = {
            "saved": 0,
            "existing": 0,
            "failed": 0,
            "deferred": 0,
            "unsupported": 0,
        }
        results[source] = totals
        # Release the read transaction before network I/O so concurrent syncs can checkpoint WAL.
        ids = [
            r[0]
            for r in archive.db.execute(
                f"""SELECT r.id FROM records r INDEXED BY by_file_version
                    LEFT JOIN file_backfill_failures f ON f.record_id=r.id AND f.version=r.version
                    WHERE {_NATIVE_FILES} ORDER BY f.attempted,r.id""",
                (source,),
            )
        ]
        fetch = close = None
        stop_source = False
        try:
            for rid in ids:
                row = archive.db.execute(
                    f"SELECT id,source,scope,key,version,parent,title,channel,coverage,state FROM records r WHERE id=? AND source=? AND kind='attachment' AND {TIME_MEMBER_RECORD}",
                    (rid, source),
                ).fetchone()
                if not row:
                    continue
                if original_path(
                    archive, source, row["scope"], row["key"], row["version"]
                ):
                    record_saved_original(archive, row, "")
                    totals["existing"] += 1
                    continue
                if source not in ("mail", "time", "lms", "telegram") or (
                    source == "telegram" and not row["key"].endswith("/file")
                ):
                    totals["unsupported"] += 1
                    continue
                if (
                    disk_full
                    or stop_source
                    or (limit is not None and attempted >= limit)
                ):
                    totals["deferred"] += 1
                    continue
                attempted += 1
                try:
                    if fetch is None:
                        if source == "telegram":
                            close, fetch = _telegram_reader()
                        else:
                            api, fetch = loader(source)
                            close = api.http.close
                    data, mime = fetch(row)
                    save_original(
                        archive,
                        source,
                        row["scope"],
                        row["key"],
                        row["version"],
                        row["title"],
                        data,
                        channel=row["channel"],
                    )
                    record_saved_original(archive, row, mime)
                    archive.db.execute(
                        "DELETE FROM file_backfill_failures WHERE record_id=?", (rid,)
                    )
                    totals["saved"] += 1
                except sqlite3.Error:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate each third-party file reader
                    detail = reason(exc)
                    disk_full = isinstance(exc, DiskReserve)
                    stop_source = (
                        fetch is None
                        or "HTTP 401" in detail
                        or "session expired" in detail.lower()
                    )
                    if not stop_source and not disk_full:
                        archive.db.execute(
                            "INSERT OR REPLACE INTO file_backfill_failures VALUES(?,?,?)",
                            (rid, row["version"], time.time_ns()),
                        )
                    totals["failed"] += 1
                    totals.setdefault("first_error", detail)
                if progress:
                    progress(source, totals.copy())
        finally:
            if close:
                close()
    return results
