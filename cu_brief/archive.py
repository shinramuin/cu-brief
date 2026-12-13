"""Queryable SQLite archive. Full scans reconcile removals after a clean traversal."""

import json
import os
import re
import sqlite3
import sys
import uuid
from array import array
from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .archive_schema import initialize
from .common import (
    SOURCES,
    Problem,
    SessionExpired,
    clean,
    now,
    reason,
    record_number,
    safe_url,
    stamp,
)
from .file_filters import (
    FILE_KINDS,
    extensions,
    has_name_index,
    suffix_predicate,
    title_terms,
)
from .progress import checkpoint
from .sync_modes import RETRYABLE_RECORD, known


def home():
    base = os.getenv("XDG_DATA_HOME")
    if not base:
        if os.name == "nt":
            base = os.environ["LOCALAPPDATA"]
        elif sys.platform == "darwin":
            base = Path.home() / "Library/Application Support"
        else:
            base = Path.home() / ".local/share"
    return Path(os.getenv("CU_BRIEF_HOME", Path(base) / "cu-brief")).expanduser()


COLUMNS = """r.id,r.source,r.scope,r.kind,r.channel,r.author,r.parent,r.key,r.title,r.url,r.published,r.due,r.state,r.coverage"""
# Remote bulk file jobs require a known membership. Unknown scopes can still be
# read locally, for example after an explicit single-thread import.
TIME_MEMBER_RECORD = "(r.source!='time' OR EXISTS(SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=1))"
VISIBLE_RECORD = "(r.source!='time' OR NOT EXISTS(SELECT 1 FROM channels c WHERE c.id=r.scope AND c.joined=0))"
VISIBLE_ISSUE = """(i.source!='time' OR NOT EXISTS(SELECT 1 FROM channels c
    WHERE c.id=substr(i.scope,1,instr(i.scope || '/','/')-1) AND c.joined=0))"""


_MATCH = "\ue000\ue001\ue000"


def _search_excerpt(text):
    """Keep the tokenizer's match in view, even after long PDF separator runs."""
    hit = text.find(_MATCH)
    start = max(0, hit - 180)
    if start:
        before = text[start:hit]
        # Prefer the start of this line or a complete word.
        start = hit - len(before.rsplit("\n", 1)[-1].lstrip())
        if start == hit - 180:
            word = re.search(r"\s+", before)
            start += word.end() if word else len(before)
    # Bound work for a whole highlighted document, even on repeated matches.
    fragment = text[start : start + 2400].replace(_MATCH, "")
    return (("… " if start else "") + fragment)[:600]


class Archive:
    def __init__(self, path=None, readonly=False, *, prepare=None):
        folder = Path(path) if path else home()
        self.folder = folder
        if readonly:
            db_path = folder / "archive.sqlite3"
            if not db_path.is_file():
                raise Problem("Archive not initialized. Run cu-brief sync first")
            self.db = sqlite3.connect(
                db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15
            )
            self.db.row_factory = sqlite3.Row
            # A single CLI/MCP response must see one snapshot across all its queries.
            self.db.execute("BEGIN")
            return
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(
            folder / "archive.sqlite3", timeout=120, isolation_level=None
        )
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            initialize(self.db, prepare)
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    @classmethod
    def for_query(cls):
        """Keep first-run initialization, then avoid schema writes on ordinary reads."""
        path = home() / "archive.sqlite3"
        return cls(readonly=path.is_file() and path.stat().st_size > 0)

    def start(self, source, *, new_only=False, content=None):
        self.db.execute(
            """INSERT INTO runs VALUES(?,?,'running','','')
          ON CONFLICT(source) DO UPDATE SET started=excluded.started,result='running',detail=''""",
            (source, now()),
        )
        self.db.commit()
        scan = Scan(self, source)
        if not new_only:
            # Only these normal imports reconcile all their rows via complete().
            # Targeted jobs and other readers can rely on a new seen tag, e.g.
            # when finalizing a single assignment after transferring files.
            scan.retain_equal = source in {"lms", "yandex"}
            # Keep previous gaps visible during a long scan and on an aborted traversal.
            scan.previous_issues = {
                (r[0], r[1])
                for r in self.db.execute(
                    "SELECT scope,detail FROM issues WHERE source=?", (source,)
                )
            }
        scan.new_only = new_only
        scan.content = content
        return scan

    def _visible_count(self, source):
        if source != "time":
            return self.db.execute(
                "SELECT count(*) FROM records WHERE source=?", (source,)
            ).fetchone()[0]
        # Jump between distinct scope keys in by_scope. A previously indexed
        # channel may have hundreds of thousands of rows. Look up membership
        # once per scope, and keep local-only thread scopes with no membership.
        return self.db.execute(
            """WITH RECURSIVE scopes(scope) AS (
                   SELECT min(scope) FROM records WHERE source='time'
                   UNION ALL
                   SELECT (SELECT scope FROM records WHERE source='time'
                           AND scope>s.scope ORDER BY scope LIMIT 1)
                   FROM scopes s WHERE s.scope IS NOT NULL
               )
               SELECT coalesce(sum((SELECT count(*) FROM records
                                    WHERE source='time' AND scope=s.scope)),0)
               FROM scopes s LEFT JOIN channels c ON c.id=s.scope
               WHERE c.joined IS NOT 0"""
        ).fetchone()[0]

    def status(self):
        output = {}
        for src in SOURCES:
            row = self.db.execute(
                "SELECT started,result,success,detail FROM runs WHERE source=?", (src,)
            ).fetchone()
            status = dict(row) if row else {"result": "never synced", "success": ""}
            status["completed_scopes"] = self.db.execute(
                f"""SELECT COUNT(*) FROM scans r WHERE r.source=?
                AND {TIME_MEMBER_RECORD}""",
                (src,),
            ).fetchone()[0]
            if src == "time":
                status["discovered_channels"] = self.db.execute(
                    "SELECT COUNT(*) FROM channels WHERE joined=1"
                ).fetchone()[0]
            if src == "handlog":
                status["retained_files"] = self.db.execute(
                    "SELECT COUNT(*) FROM records WHERE source='handlog' AND kind='archived attachment'"
                ).fetchone()[0]
            if src in ("handlog", "time"):
                status["unavailable_files"] = self.db.execute(
                    f"""SELECT COUNT(*) FROM records r WHERE r.source=? AND {VISIBLE_RECORD}
                       AND r.kind='attachment' AND r.coverage='unavailable'
                       AND r.coverage NOT IN ('text','directory')""",
                    (src,),
                ).fetchone()[0]
            if src in ("lms", "mail", "time"):
                status["unavailable_linked_files"] = self.db.execute(
                    f"""SELECT COUNT(*) FROM records r WHERE +r.source=? AND {TIME_MEMBER_RECORD}
                       AND r.kind='linked attachment' AND r.coverage='unavailable'""",
                    (src,),
                ).fetchone()[0]
            status["records"] = self._visible_count(src)
            status["files_needing_extraction"] = self.db.execute(
                f"""SELECT count(*) FROM records r WHERE r.source=? AND {VISIBLE_RECORD}
                    AND r.coverage NOT IN ('text','directory')""",
                (src,),
            ).fetchone()[0]
            status["issues"] = [
                dict(r)
                for r in self.db.execute(
                    f"SELECT i.scope,i.detail FROM issues i WHERE i.source=? AND {VISIBLE_ISSUE}",
                    (src,),
                )
            ]
            output[src] = status
        return output

    def search(
        self,
        query="",
        source="",
        channel="",
        offset=0,
        limit=30,
        *,
        record_ids=None,
        time_scope=None,
        files_only=False,
        phrase=False,
        whole_numbers=False,
        file_type="all",
        name_only=False,
        added_first=False,
    ):
        if (
            type(phrase) is not bool
            or type(whole_numbers) is not bool
            or type(files_only) is not bool
            or type(added_first) is not bool
        ):
            raise Problem("Invalid text filter")
        suffixes = extensions(file_type, name_only)
        files_only = files_only or name_only or bool(suffixes)
        conditions, args = [VISIBLE_RECORD], []
        table = "records r"
        sort = "r.published DESC,r.id"
        preview = "substr(r.body,1,600)"
        query = query.strip()
        target = record_number(query)
        ranked = bool(query) and target is None
        by_suffix = (
            bool(suffixes) and not query and record_ids is None and time_scope is None
        )
        if ranked or by_suffix:
            names = (by_suffix or name_only) and has_name_index(self.db)
            table = (
                "file_names AS idx" if names else "idx"
            ) + " CROSS JOIN records r ON r.id=idx.rowid"
            conditions.append("file_names MATCH ?" if names else "idx MATCH ?")
            if by_suffix:
                args.append(title_terms(suffixes))
        if target is not None:
            if not target:
                return []
            conditions.append("r.id=?")
            args.append(target)
            if time_scope is not None:
                preview = "''"
        elif ranked:
            tokens = re.findall(r"[^\W_]+", query, re.UNICODE)
            if not tokens:
                return []
            # Only literal alphanumeric tokens enter the FTS expression. Phrase
            # searches use adjacent whole tokens in one indexed field.
            if phrase:
                if len(query) > 320 or len(tokens) > 32:
                    raise Problem("Limit phrases to 320 characters and 32 words")
                terms = '"' + " ".join(tokens) + '"'
            else:
                terms = " AND ".join(
                    f'"{t}"'
                    if whole_numbers and t.isascii() and t.isdecimal()
                    else f'"{t}"*'
                    for t in tokens
                )
            # Keep FTS as the outer loop. Its built-in rank uses BM25 and can
            # stop fetching record bodies once the visible page has been filled.
            args.append(f"title:({terms})" if name_only else terms)
            sort = "idx.rank"
            if not name_only:
                preview = f"substr(snippet(idx, 1, '{_MATCH}', '', ' … ', 36),1,32768)"
                if phrase or len(tokens) == 1:
                    # The first highlight is already a full match. Avoid
                    # scoring all passages in a long document.
                    preview = f"""CASE WHEN length(CAST(r.body AS BLOB)) BETWEEN 32768 AND 2097152
                        THEN highlight(idx, 1, '{_MATCH}', '')
                        ELSE {preview} END"""
        if record_ids is not None:
            if not record_ids:
                return []
            if ranked:
                # Bound the FTS scan, then test exact membership without
                # causing a separate full prefix scan for every record ID.
                conditions.append(
                    "idx.rowid BETWEEN ? AND ? AND +idx.rowid IN (SELECT value FROM json_each(?))"
                )
                args.extend((min(record_ids), max(record_ids), json.dumps(record_ids)))
            else:
                conditions.append("r.id IN (SELECT value FROM json_each(?))")
                args.append(json.dumps(record_ids))
                sort = "r.id DESC"
                preview = "''"
        if source:
            # On small sources, check membership before loading bodies. Unary
            # + keeps one FTS scan and lets SQLite rank only the surviving hits.
            # For larger sets FTS's rank order avoids making extra excerpts.
            small = (
                ranked
                and not (added_first or name_only)
                and record_ids is None
                and time_scope is None
                and self.db.execute(
                    "SELECT 1 FROM records WHERE source=? LIMIT 1 OFFSET 1024",
                    (source,),
                ).fetchone()
                is None
            )
            if small:
                conditions.append(
                    "+idx.rowid IN (SELECT id FROM records WHERE source=?)"
                )
                sort = "+idx.rank,idx.rowid"
            else:
                conditions.append("r.source=?")
            args.append(source)
        if channel:
            conditions.append("r.channel=?")
            args.append(channel)
        if time_scope is not None:
            conditions.extend(["r.source='time'", "r.scope=?"])
            args.append(time_scope)
            if ranked:
                # Bound the FTS scan by the enclosing range, including files.
                # The exact scope filter above still excludes interleaved rows.
                bounds = self.db.execute(
                    "SELECT min(id),max(id) FROM records WHERE source='time' AND scope=?",
                    (time_scope,),
                ).fetchone()
                if bounds[0] is None:
                    return []
                conditions.append("idx.rowid BETWEEN ? AND ?")
                args.extend(bounds)
            elif files_only:
                # Order the files in this room, without walking all of Time
                # in publication order to find a possibly empty result.
                sort = "+r.published DESC,+r.id"
            if not query and record_ids is None and not files_only:
                conditions.append("r.kind IN ('message','reply')")
                sort = "r.published DESC,r.id DESC"
            else:
                conditions.append("r.kind!='channel'")
        if files_only:
            conditions.append(f"r.kind IN {FILE_KINDS}")
        if suffixes:
            constraint, patterns = suffix_predicate(suffixes)
            conditions.append(constraint)
            args.extend(patterns)
        if added_first:
            # Walk local IDs in reverse. This can stop FTS as soon as the
            # visible page fills, without scoring all matches for relevance.
            sort = "idx.rowid DESC" if ranked or by_suffix else "r.id DESC"
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        query_sql = f"SELECT {COLUMNS},{preview} AS excerpt FROM {table}{where} ORDER BY {sort} LIMIT ? OFFSET ?"
        rows = self.db.execute(
            query_sql, (*args, min(max(1, limit), 200), max(0, offset))
        )
        results = []
        for row in rows:
            item = dict(row)
            if ranked and not name_only:
                item["excerpt"] = _search_excerpt(item["excerpt"])
            results.append(item)
        return results

    def read(self, record_id, offset=0, length=20000, *, visible_only=False):
        # A manual CLI read by an exact ID doubles as historical recovery.
        # Agent and desktop navigation stay within the current search scope.
        visibility = f"AND {VISIBLE_RECORD}" if visible_only else ""
        row = self.db.execute(
            f"""SELECT {COLUMNS},substr(r.body,?,?) AS text,length(r.body) AS total_chars
                                   FROM records r WHERE r.id=? {visibility}""",
            (1 + max(0, offset), min(max(1, length), 50000), record_id),
        ).fetchone()
        return dict(row) if row else None

    def related(self, record_id, offset=0, limit=40):
        src = self.db.execute(
            f"SELECT source,scope,key,parent FROM records r WHERE r.id=? AND {VISIBLE_RECORD}",
            (record_id,),
        ).fetchone()
        if not src:
            return []
        source, scope, key, parent = src
        # A mail thread can cross folders. Other sources stay in the same scope.
        scope_filter = "" if source == "mail" else "AND scope=:scope"
        # Separate parent and key probes. An OR here scans the entire channel.
        return [
            dict(r)
            for r in self.db.execute(
                f"""SELECT {COLUMNS},substr(r.body,1,400) excerpt FROM records r
                    WHERE r.id!=:id AND {VISIBLE_RECORD} AND r.id IN (
                        SELECT id FROM records WHERE source=:source {scope_filter}
                            AND parent IN (:key, :parent)
                        UNION ALL
                        SELECT id FROM records WHERE source=:source {scope_filter}
                            AND key=:parent
                    )
                    ORDER BY r.published,r.id LIMIT :limit OFFSET :offset""",
                {
                    "source": source,
                    "scope": scope,
                    "id": record_id,
                    "key": key,
                    "parent": parent or None,
                    "limit": max(1, min(200, limit)),
                    "offset": max(0, offset),
                },
            )
        ]


class Scan:
    def __init__(self, archive, source):
        self.archive = archive
        self.db = archive.db
        self.source = source
        self.tag = uuid.uuid4().hex
        self.problem_count = 0
        self.previous_issues = set()
        self.calendar_cursors = {}
        # A long history scan can verify hundreds of thousands of rows. Keep
        # only signed SQLite rowids. SQL membership ignores repeated sightings.
        self._retained = defaultdict(lambda: array("q"))
        self.retain_equal = False
        self.on_record = None
        self.content = (
            None  # Explicit desktop/CLI profile, or the reader's existing default.
        )
        self.new_only = False

    def issue(self, scope, detail):
        self.problem_count += 1
        self.previous_issues.discard((str(scope), detail))
        self.db.execute(
            "INSERT OR IGNORE INTO issues VALUES(?,?,?)", (self.source, scope, detail)
        )

    @contextmanager
    def guard(self, scope):
        try:
            yield
        except (sqlite3.Error, SessionExpired):
            # Neither a broken archive nor a confirmed expired session can be
            # fixed by requesting every remaining scope with the same client.
            raise
        except Exception as exc:  # noqa: BLE001 - isolate individual source scopes
            self.issue(scope, reason(exc))

    def put(
        self,
        scope,
        key,
        kind,
        title,
        body="",
        url="",
        *,
        channel="",
        author="",
        parent="",
        published="",
        due="",
        state="",
        coverage="text",
        version="",
        agenda=False,
        message_batch=None,
    ):
        # Generated dates reflect the latest schedule even in append mode.
        # Source iCal records and attachments still obey both history guards.
        if agenda and not (
            self.source == "yandex"
            and (
                kind == "event"
                or (kind == "calendar task" and str(key).startswith("occurrence/"))
            )
        ):
            raise ValueError("Only calendar occurrences can update the agenda")
        # Time already checked a page of buffered messages together. The
        # upsert below still protects concurrent inserts when the batch lands.
        if not agenda and message_batch is None and known(self, scope, key):
            return
        if (
            self.content
            and kind in ("attachment", "linked attachment")
            and coverage in ("unavailable", "unparsed")
        ):
            kept = self.db.execute(
                """UPDATE records SET seen=? WHERE source=? AND scope=? AND key=? AND version=?
                   AND coverage IN ('text','partial','deferred','original')""",
                (self.tag, self.source, str(scope), str(key), str(version)),
            )
            if kept.rowcount:
                self.issue(
                    scope,
                    "Could not upgrade attachment extraction; kept the previously indexed version.",
                )
                return
        values = (
            self.source,
            str(scope),
            str(key),
            kind,
            clean(title),
            clean(body),
            safe_url(url),
            clean(channel),
            clean(author),
            str(parent),
            stamp(published),
            stamp(due),
            str(state),
            coverage,
            str(version),
        )
        if message_batch is not None:
            if kind not in ("message", "reply"):
                raise ValueError("Only posts can be buffered")
            message_batch.append(values)
        elif (
            self._write(values, agenda=agenda, reuse_equal=self.retain_equal)
            and self.on_record
        ):
            self.on_record()

    def write_messages(self, batch):
        """One short transaction over already prepared rows, then report progress."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            count = sum(self._write(row, reuse_equal=True) for row in batch)
        if self.on_record:
            for _ in range(count):
                self.on_record()

    def _write(self, values, *, agenda=False, reuse_equal=False):
        if reuse_equal and not self.new_only:
            row = self.db.execute(
                """SELECT id FROM records WHERE source=? AND scope=? AND key=?
                   AND (kind,title,body,url,channel,author,parent,published,due,state,coverage,version)
                     = (?,?,?,?,?,?,?,?,?,?,?,?)""",
                values,
            ).fetchone()
            if row is not None:
                self.retain(values[1], row[0])
                return True
        write = self.db.execute(
            f"""INSERT INTO records AS r(id,source,scope,key,kind,title,body,url,channel,author,parent,
             published,due,state,coverage,version,seen) VALUES(
             max(coalesce((SELECT max(id) FROM records),0),
                 coalesce((SELECT highest FROM retired_record_id),0))+1,
             ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
             ON CONFLICT(source,scope,key) DO UPDATE SET
             kind=excluded.kind,title=excluded.title,body=excluded.body,url=excluded.url,
             channel=excluded.channel,author=excluded.author,parent=excluded.parent,published=excluded.published,
             due=excluded.due,state=excluded.state,coverage=excluded.coverage,version=excluded.version,seen=excluded.seen
             WHERE NOT ? OR {RETRYABLE_RECORD}""",
            (*values, self.tag, self.new_only and not agenda),
        )

        return write.rowcount > 0

    def retain(self, scope, *record_ids):
        """Keep unchanged rows during this scan without rewriting their bodies.

        A clean scope is reconciled in complete(). Interrupted scans never
        delete anything, so these IDs do not need to be persisted.
        """
        if record_ids and not self.new_only:
            self._retained[str(scope)].extend(record_ids)

    def cached(self, scope, key, version):
        row = self.db.execute(
            """SELECT id FROM records WHERE source=? AND scope=? AND key=?
              AND version=? AND coverage='text'""",
            (self.source, scope, key, str(version)),
        ).fetchone()
        if row is None:
            return False
        self.retain(scope, row[0])
        if self.on_record:
            self.on_record()
        return True

    def checkpoint(self, scope, force=False):
        row = self.db.execute(
            "SELECT cursor,last_full FROM scans WHERE source=? AND scope=?",
            (self.source, scope),
        ).fetchone()
        if self.new_only:
            append = self.db.execute(
                "SELECT cursor FROM new_entry_cursors WHERE source=? AND scope=?",
                (self.source, scope),
            ).fetchone()
            # Time and Telegram both use increasing decimal cursors. A later
            # ordinary sync may have advanced past our last append-only run.
            values = [int(r[0]) for r in (row, append) if r and r[0]]
            return str(max(values)) if values else None
        expired = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        return None if force or not row or row[1] < expired else row[0]

    def complete(self, scope, cursor="", full=True):
        checkpoint()
        if self.new_only:
            if cursor != "":
                self.db.execute(
                    "INSERT OR REPLACE INTO new_entry_cursors VALUES(?,?,?)",
                    (self.source, scope, str(cursor)),
                )
            return
        retained = self._retained.get(str(scope)) if full else None
        # A single bound array also handles scopes larger than SQLite's
        # parameter limit. Prepare it before taking the writer lock.
        guard = "AND r.id NOT IN (SELECT value FROM json_each(?))" if retained else ""
        check = (self.source, scope, self.tag)
        if retained:
            check += (json.dumps(list(retained)),)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if full:
                if self.source == "yandex":
                    prefix = f"ics/{scope}/"
                    self.db.execute(
                        "DELETE FROM new_entry_cursors WHERE source='yandex' AND substr(scope,1,length(?))=?",
                        (prefix, prefix),
                    )
                    # A clean history check can seed the next incremental
                    # pass. Publish only the resources verified in this scan.
                    self.db.executemany(
                        "INSERT INTO new_entry_cursors VALUES('yandex',?,?)",
                        self.calendar_cursors.pop(scope, {}).items(),
                    )
                if (
                    self.source == "handlog"
                    and self.db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_originals'"
                    ).fetchone()
                ):
                    # A directory migration can drop links without changing the
                    # article ID. Keep original citations and FTS rows, but never
                    # present those files as part of the current article.
                    self.db.execute(
                        f"""UPDATE records AS r SET kind='archived attachment'
                           WHERE r.source=? AND r.scope=? AND r.seen!=? {guard}
                             AND r.kind='attachment' AND EXISTS (
                               SELECT 1 FROM file_originals f WHERE f.source=r.source
                               AND f.scope=r.scope AND f.key=r.key AND f.version=r.version)""",
                        check,
                    )
                self.db.execute(
                    f"""DELETE FROM records AS r WHERE source=? AND scope=? AND seen!=? {guard}
                       AND kind NOT IN ('linked attachment','archived attachment')""",
                    check,
                )
            self.db.execute(
                """INSERT INTO scans VALUES(?,?,?,?) ON CONFLICT(source,scope) DO UPDATE SET
                 cursor=excluded.cursor,last_full=CASE WHEN excluded.last_full='' THEN scans.last_full ELSE excluded.last_full END""",
                (self.source, scope, str(cursor), now() if full else ""),
            )

    def stop(self):
        # Retain earlier success, completed scopes, saved rows and open issues.
        self.db.execute(
            "UPDATE runs SET result='stopped',detail='' WHERE source=? AND result='running'",
            (self.source,),
        )

    def finish(self, error=""):
        # Publish the terminal status and its coverage changes as one snapshot.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._record_result(error)

    def _record_result(self, error):
        if error:
            self.issue("account", error)
        elif self.previous_issues:
            self.db.executemany(
                "DELETE FROM issues WHERE source=? AND scope=? AND detail=?",
                (
                    (self.source, scope, detail)
                    for scope, detail in self.previous_issues
                    # A partial traversal cannot vouch for unvisited scopes.
                    if not self.problem_count or scope == "account"
                ),
            )
        # An append-only run leaves historical gaps intact. Its result describes
        # the entries checked in this run, including any recurring issue it observed.
        n = (
            self.problem_count
            if self.new_only
            else self.db.execute(
                f"SELECT count(*) FROM issues i WHERE i.source=? AND {VISIBLE_ISSUE}",
                (self.source,),
            ).fetchone()[0]
        )
        if self.new_only and not n:
            self.db.execute(
                "DELETE FROM issues WHERE source=? AND scope='account'", (self.source,)
            )
        self.db.execute(
            """UPDATE runs SET result=?,detail=?,success=CASE WHEN ?=0 THEN ? ELSE success END WHERE source=?""",
            (
                "failed" if error else "partial" if n else "ok",
                error or (f"{n} coverage issue(s)" if n else ""),
                n,
                now(),
                self.source,
            ),
        )
        return not n
