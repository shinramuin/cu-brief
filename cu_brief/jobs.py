"""Coordinate imports and file maintenance independently of the CLI and desktop."""

import contextlib
import importlib
import sys
import time

from cu_brief import locking as fcntl

from .archive import EMPTY_ATTACHMENT_TEXT, VISIBLE_RECORD, Scan
from .auth import configured_sources, credentials
from .common import SOURCES, Problem, reason


def _acquire(locks, archive, name, *, wait=False):
    handle = locks.enter_context((archive.folder / (name + ".lock")).open("a"))
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        return False
    return True


@contextlib.contextmanager
def maintenance(archive, source, *, wait=False):
    """Exclude writers in a fixed order, including a concurrent Time recent pass."""
    names = [source + ".files"]
    if source == "time":
        names.append("time.new")
    names.append(source)
    with contextlib.ExitStack() as locks:
        yield all(_acquire(locks, archive, name, wait=wait) for name in names)


def collect_links(archive, source, limit=None, *, content=None, new_only=False):
    if source not in ("lms", "time", "mail"):
        return {}
    from .linked_files import sync_links

    with (archive.folder / (source + ".links.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return sync_links(
            archive, source, limit=limit, content=content, new_only=new_only
        )


class SourceProgress:
    def __init__(self, source, emit):
        self.source = source
        self.emit = emit
        self.records = 0
        self.next_update = 0

    def stage(self, stage):
        if self.emit:
            self.emit({"source": self.source, "stage": stage, "records": self.records})

    def record(self, stage="reading"):
        self.records += 1
        at = time.monotonic()
        if at >= self.next_update:
            self.stage(stage)
            self.next_update = at + 1


@contextlib.contextmanager
def locked_scan(archive, source, new_only, content):
    with contextlib.ExitStack() as locks:
        recent_time = source == "time" and new_only
        if recent_time and not _acquire(locks, archive, "time.new"):
            yield None
        elif _acquire(locks, archive, source):
            yield archive.start(source, new_only=new_only, content=content)
        elif recent_time:
            from .sources.time import RecentTimeScan

            yield RecentTimeScan.during_import(archive, content)
        else:
            yield None


def sync(
    archive, sources=None, full=False, *, progress=None, new_only=False, content=None
):
    if not sources:
        sources = configured_sources()
    sources = list(dict.fromkeys(sources))
    if progress:
        progress({"sources": sources})
    if not sources:
        raise Problem("Connect a source with cu-brief connect before the first sync")
    ok = True
    for source in sources:
        report = SourceProgress(source, progress)
        with locked_scan(archive, source, new_only, content) as scan:
            if scan is None:
                report.stage("busy")
                print(source + ": sync already running", file=sys.stderr)
                ok = False
                continue
            report.stage("reading")
            if progress:
                scan.on_record = report.record
            error = ""
            try:
                creds = {} if source == "handlog" else credentials(source)
                importlib.import_module("cu_brief.sources." + source).sync(
                    scan, creds, full
                )
                if source in ("lms", "time", "mail"):
                    report.stage("files")
                    links = collect_links(
                        archive, source, content=content, new_only=new_only
                    )
                    if links.get("failed"):
                        scan.issue(
                            "linked files",
                            f"{links['failed']} university-hosted file links unavailable",
                        )
            except KeyboardInterrupt:
                scan.finish("Import interrupted")
                raise
            except Exception as exc:  # noqa: BLE001 - report the failed source and continue others
                error = reason(exc)
            complete = scan.finish(error)
            report.stage("failed" if error else "done" if complete else "partial")
            ok = complete and ok
            print(
                f"{source}: {error or ('partial' if scan.problem_count else 'synced')}",
                file=sys.stderr,
                flush=True,
            )
    return ok


def parse_saved(archive, sources, content, progress):
    from .extract import SAVED_PARSE_COVERAGE, parse_deferred

    # Keep both scans on sparse indexes, including files mislabeled by older readers.
    pending = {
        row[0]
        for row in archive.db.execute(
            f"""SELECT source FROM records r WHERE {VISIBLE_RECORD} AND {SAVED_PARSE_COVERAGE}
                UNION SELECT source FROM records r INDEXED BY by_empty_attachment_text
                WHERE {VISIBLE_RECORD} AND {EMPTY_ATTACHMENT_TEXT}"""
        )
    }
    sources = [s for s in dict.fromkeys(sources or SOURCES) if s in pending]
    if progress:
        progress({"sources": sources})
    ok = True
    for source in sources:
        report = SourceProgress(source, progress)
        with maintenance(archive, source) as acquired:
            if not acquired:
                report.stage("busy")
                if not progress:
                    print(f"{source}: source busy", file=sys.stderr)
                ok = False
                continue
            report.stage("local")
            complete = parse_deferred(
                archive, source, content, lambda report=report: report.record("local")
            )
            report.stage("done" if complete else "partial")
            if not progress:
                print(
                    f"{source}: processed {report.records} local files"
                    + ("" if complete else " (partial)"),
                    file=sys.stderr,
                )
            ok = ok and complete
    return ok


def sync_thread(archive, post_id):
    """Like a recent pass, a targeted thread can coexist with a history traversal."""
    from .sources.time import refresh_thread

    with contextlib.ExitStack() as locks:
        if not _acquire(locks, archive, "time.new"):
            raise Problem("Another Time update is still running")
        return refresh_thread(archive, credentials("time"), post_id)


def retry_time(archive, *, wait=False):
    """Repair known channel gaps without recording a source-wide refresh."""
    from .sources import time as time_source

    with maintenance(archive, "time", wait=wait) as acquired:
        if not acquired:
            raise Problem("Time busy. Use retry-time --wait to queue one retry")
        targets = {
            row[0]
            for row in archive.db.execute(
                """SELECT DISTINCT c.id FROM issues i JOIN channels c
                   ON c.id=substr(i.scope,1,instr(i.scope || '/','/')-1)
                   WHERE i.source='time' AND c.joined=1"""
            )
        }
        if not targets:
            return True
        scan = Scan(archive, "time")
        time_source.sync(scan, credentials("time"), full=True, only_channels=targets)
        return not scan.problem_count


def _save_files(archive, source, limit):
    from .handlog_files import backfill as handbook_files
    from .retry_files import backfill

    if source == "handlog":
        result = handbook_files(archive, limit=limit)
    else:
        result = backfill(archive, [source], limit=limit)[source]
    remaining = (
        None
        if limit is None
        else max(0, limit - result.get("saved", 0) - result.get("failed", 0))
    )
    links = collect_links(archive, source, limit=remaining)
    if links:
        result["linked_files"] = links
    return result


def file_jobs(archive, sources, *, retry, limit=None, wait=False, report=None):
    """Run each requested source once. A busy source never starts a download."""
    from .retry_files import retry as retry_files

    defaults = (
        ("lms", "mail", "time")
        if retry
        else ("lms", "mail", "handlog", "time", "telegram", "yandex")
    )
    results = {}
    ok = True
    for source in dict.fromkeys(sources or defaults):
        with maintenance(archive, source, wait=wait) as acquired:
            if not acquired:
                values = {"status": "Source busy"}
                ok = False
            elif retry:
                values = retry_files(archive, [source]).get(source)
                if values is None:
                    continue
            else:
                values = _save_files(archive, source, limit)
            if (
                values.get("failed")
                or (retry and values.get("deferred"))
                or values.get("unsupported")
                or values.get("linked_files", {}).get("failed")
            ):
                ok = False
            results[source] = values
            if report:
                report({source: values})
    return results, ok
