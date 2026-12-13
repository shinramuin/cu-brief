"""Entry points for sign-in, sync, local briefs, scheduled jobs and AI clients."""

import argparse
import contextlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import get_args

from .archive import VISIBLE_RECORD, Archive
from .auth import connect
from .catalog import View
from .common import SOURCES, AgendaView, DisplayZone, ReviewSource, reason
from .file_filters import FileType
from .jobs import (
    check_day,
    check_deadlines,
    check_scores,
    file_jobs,
    parse_saved,
    refresh_assignment,
    retry_time,
    sync,
    sync_thread,
)
from .progress import StopRequested, desktop_control
from .sync_modes import PROFILES
from .time_chats import Category


def dump(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def print_progress(event):
    with contextlib.suppress(BrokenPipeError):
        print(json.dumps(event), flush=True)


def atomic_text(path, text):
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf-8"
    ) as f:
        name = f.name
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            Path(name).unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def job(a, args):
    from .attention import brief

    ok = sync(a, args.source, args.full)
    output = brief(a, args.days)
    atomic_text(a.folder / "brief.md", output)
    return ok


def bounded(low, high):
    def parse(value):
        i = int(value)
        if not low <= i <= high:
            raise argparse.ArgumentTypeError(f"choose a value between {low} and {high}")
        return i

    return parse


def _matching_options(parser):
    parser.add_argument(
        "--added-first",
        action="store_true",
        help="List records most recently added to this archive first, regardless of publication date.",
    )
    parser.add_argument(
        "--file-type",
        choices=get_args(FileType),
        default="all",
        help="Limit results to a file format by its last extension. Code includes Jupyter notebooks.",
    )
    parser.add_argument(
        "--name-only",
        action="store_true",
        help="Search file names only. Implies files only.",
    )
    parser.add_argument(
        "--whole-numbers",
        action="store_true",
        help="Match standalone numbers exactly while keeping word prefixes (case 3 excludes case 30)",
    )
    parser.add_argument(
        "--phrase",
        action="store_true",
        help="Match consecutive whole words in one field, ignoring case and punctuation",
    )


def arguments():
    parser = argparse.ArgumentParser(
        prog="cu-brief", description="Sync and search your Central University archive."
    )
    cmd = parser.add_subparsers(dest="cmd", required=True)
    p = cmd.add_parser("connect", help="Sign in locally, using the desktop keyring")
    p.add_argument(
        "--progress-json",
        action="store_true",
        help="Report CU sign-in stages as JSON lines",
    )
    p.add_argument(
        "source",
        choices=("account", "cu", "yandex-caldav", *SOURCES),
        help="account checks LMS, Time, Mail and Calendar in one browser session",
    )
    cmd.add_parser(
        "check-connections",
        help="Check saved university sessions without opening sign-in",
    )
    thread = cmd.add_parser(
        "sync-thread", help="Import one Time thread and its files from a Time post ID"
    )
    thread.add_argument("post_id")
    for action, description in (
        ("check-day", "Check LMS deadlines and refresh Yandex Calendar only"),
        ("check-deadlines", "Check LMS deadlines, task grades and submission status"),
        ("check-scores", "Refresh LMS course totals, blockers and activity scores"),
    ):
        p = cmd.add_parser(action, help=description)
        p.add_argument(
            "--progress-json", action="store_true", help="Stream progress as JSON lines"
        )
    p = cmd.add_parser(
        "refresh-assignment",
        help="Load one archived LMS assignment, its instructions, comments and attached files",
    )
    p.add_argument("id", type=bounded(1, 2**63 - 1), help="Local archive record ID")
    p.add_argument("--content", choices=PROFILES, default="text")
    p.add_argument(
        "--progress-json", action="store_true", help="Stream progress as JSON lines"
    )
    for name in ("sync", "run", "watch"):
        p = cmd.add_parser(
            name,
            help={
                "sync": "Refresh the archive",
                "run": "Sync and write the brief",
                "watch": "Run on a recurring schedule",
            }[name],
        )
        p.add_argument(
            "--source",
            choices=SOURCES,
            action="append",
            help="Repeat to limit the run to selected sources",
        )
        scope_flags = p.add_mutually_exclusive_group() if name == "sync" else p
        scope_flags.add_argument(
            "--full",
            action="store_true",
            help="Reconcile full history, including old message edits",
        )
        if name != "sync":
            p.add_argument("--days", type=bounded(1, 90), default=7)
        else:
            scope_flags.add_argument(
                "--new-only",
                action="store_true",
                help="Append unseen entries without reconciling old records",
            )
            scope_flags.add_argument(
                "--saved-files",
                action="store_true",
                help="Retry deferred or failed extraction from saved originals without contacting sources",
            )
            p.add_argument(
                "--content",
                choices=PROFILES,
                help="Text documents, text plus image OCR, or all including speech",
            )
            p.add_argument(
                "--progress-json",
                action="store_true",
                help="Stream source progress as JSON lines",
            )
        if name == "watch":
            p.add_argument("--every-minutes", type=bounded(1, 525600), default=360)
    repair = cmd.add_parser(
        "retry-time",
        help="Revisit channel history scopes that failed on the last import",
    )
    repair.add_argument(
        "--wait",
        action="store_true",
        help="Wait for an active Time sync before retrying once",
    )
    retry = cmd.add_parser(
        "retry-files",
        help="Retry incomplete LMS, Time, and mail files with the available decoders",
    )
    retry.add_argument("--source", choices=("lms", "time", "mail"), action="append")
    files = cmd.add_parser(
        "save-files", help="Download missing originals into the private file library"
    )
    files.add_argument(
        "--source",
        choices=("lms", "mail", "time", "handlog", "telegram", "yandex"),
        action="append",
    )
    files.add_argument(
        "--limit", type=bounded(1, 1000000), help="Max new download attempts per source"
    )
    files.add_argument(
        "--wait",
        action="store_true",
        help="Queue this one-time import behind an active file import",
    )
    cmd.add_parser("status", help="Inspect source coverage and failures")
    cmd.add_parser(
        "local-reader", help="Serve desktop read requests over standard input"
    )
    p = cmd.add_parser(
        "scores", help="Read saved LMS course totals, blockers and individual results"
    )
    p.add_argument("--course", type=bounded(1, 2**63 - 1), help="LMS course ID")
    p.add_argument(
        "--with-work",
        action="store_true",
        help="Include saved open assignments and deadline freshness",
    )
    p.add_argument(
        "--work-offset",
        type=bounded(0, 2**31 - 1),
        default=0,
        help="Offset in each assignment group",
    )
    p.add_argument(
        "--zone",
        choices=get_args(DisplayZone),
        default="desktop",
        help="Display timezone for --with-work",
    )
    p = cmd.add_parser("gaps", help="List records with incomplete extraction")
    p.add_argument("--offset", type=int, default=0)
    p = cmd.add_parser("search", help="Search the complete archive, or browse by date")
    p.add_argument(
        "query",
        nargs="?",
        default="",
        help="Words or a quoted local record number such as '#123'",
    )
    _matching_options(p)
    p.add_argument(
        "--files-only", action="store_true", help="Limit results to file entries"
    )
    p.add_argument("--source", choices=SOURCES, default="")
    p.add_argument("--channel", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=bounded(1, 200), default=30)
    p = cmd.add_parser(
        "changes", help="List recent local arrivals and edits by observation time"
    )
    p.add_argument("--hours", type=bounded(1, 720), default=24)
    p.add_argument("--source", choices=SOURCES, default="")
    p.add_argument("--offset", type=bounded(0, 2**63 - 1), default=0)
    p.add_argument("--limit", type=bounded(1, 50), default=20)
    p = cmd.add_parser(
        "checklist",
        help="Read one saved LMS assignment, submission evidence and lesson materials",
    )
    p.add_argument("id", type=bounded(1, 2**63 - 1))
    p = cmd.add_parser(
        "browse-lms",
        help="Browse saved courses, lessons, assignments and files by LMS IDs",
    )
    for level in ("course", "topic", "lesson"):
        p.add_argument("--" + level, type=bounded(1, 2**63 - 1), default=0)
    p.add_argument("--view", choices=get_args(View), default="auto")
    p.add_argument("--query", default="")
    _matching_options(p)
    p.add_argument("--offset", type=bounded(0, 2**31 - 1), default=0)
    p.add_argument("--limit", type=bounded(1, 50), default=20)
    p = cmd.add_parser(
        "entry", help="Read dashboard entry contents and attachment availability"
    )
    p.add_argument("id", type=int)
    p = cmd.add_parser(
        "agenda", help="Read saved events and open deadlines by local date"
    )
    p.add_argument(
        "--start", default="", metavar="YYYY-MM-DD", help="First day, defaults to today"
    )
    p.add_argument("--days", type=bounded(1, 91), default=2)
    p.add_argument("--view", choices=get_args(AgendaView), default="all")
    p.add_argument("--zone", choices=get_args(DisplayZone), default="desktop")
    p.add_argument("--limit", type=bounded(1, 50), default=30)
    p.add_argument("--offset", type=bounded(0, 2**31 - 1), default=0)
    p = cmd.add_parser(
        "browse-time",
        help="Find local Time conversations or search one by a saved record ID",
    )
    p.add_argument("--chat-record", type=bounded(1, 2**63 - 1), default=0)
    p.add_argument("--category", choices=get_args(Category), default="all")
    p.add_argument("--query", default="")
    _matching_options(p)
    p.add_argument("--files-only", action="store_true")
    p.add_argument("--limit", type=bounded(1, 50), default=20)
    p.add_argument("--offset", type=bounded(0, 2**31 - 1), default=0)
    p = cmd.add_parser(
        "review-messages",
        help="Find possible requests and deadlines in recent saved messages",
    )
    p.add_argument("--hours", type=bounded(1, 336), default=72)
    p.add_argument("--source", choices=get_args(ReviewSource), default="all")
    p.add_argument("--offset", type=bounded(0, 2**31 - 1), default=0)
    p.add_argument("--limit", type=bounded(1, 50), default=15)
    p = cmd.add_parser(
        "time-thread",
        help="Read saved Time replies or nearby messages by local record ID",
    )
    p.add_argument("id", type=int)
    direction = p.add_mutually_exclusive_group()
    direction.add_argument("--offset", type=bounded(0, 2**31 - 1), help="Reply offset")
    direction.add_argument(
        "--nearby", action="store_true", help="Show the surrounding chat"
    )
    direction.add_argument(
        "--before", type=bounded(1, 2**63 - 1), help="Continue from earlier"
    )
    direction.add_argument(
        "--after", type=bounded(1, 2**63 - 1), help="Continue from later"
    )
    p.add_argument("--limit", type=bounded(1, 20), default=6)
    p = cmd.add_parser("open-original", help="Open a saved document or its folder")
    p.add_argument("id", type=int)
    p.add_argument("--folder", action="store_true")
    for name in ("read", "related"):
        p = cmd.add_parser(name)
        p.add_argument("id", type=int)
        p.add_argument("--offset", type=int, default=0)
    p = cmd.add_parser(
        "brief", help="Show locally identified tasks and calendar events"
    )
    p.add_argument("--days", type=bounded(1, 90), default=7)
    p.add_argument(
        "--save",
        action="store_true",
        help="Save the local report to the archive directory",
    )
    p = cmd.add_parser(
        "mcp", help="Start the local archive MCP server on standard input/output"
    )
    p.add_argument(
        "--drafts",
        nargs="+",
        choices=("lms", "time", "mail"),
        default=[],
        help="Allow the agent to prepare local drafts for these services",
    )
    cmd.add_parser("drafts", help="List local messages awaiting review")
    p = cmd.add_parser(
        "review-draft", help="Review one exact message in a native CU Brief window"
    )
    p.add_argument("id")
    return parser.parse_args()


def main():
    os.umask(0o077)
    readers = Path(__file__).resolve().parents[1] / ".file-readers/bin"
    if readers.is_dir():
        os.environ["PATH"] = str(readers) + os.pathsep + os.environ.get("PATH", "")
    args = arguments()
    try:
        if args.cmd == "local-reader":
            from .local_reader import serve

            serve(sys.stdin.buffer, sys.stdout.buffer)
            return 0
        if args.cmd == "check-connections":
            from .auth import account_status

            dump(account_status())
            return 0
        if args.cmd == "connect":
            if args.progress_json:
                from .auth import connect_progress

                return 0 if connect_progress(args.source, print_progress) else 1
            connect(args.source)
            return 0
        if args.cmd == "mcp":
            from .agent import register_draft_tools, server

            if args.drafts:
                register_draft_tools(args.drafts)
            server.run(transport="stdio")
            return 0
        if args.cmd == "scores":
            from .standing import scorebook

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                result = scorebook(archive, args.course)
                if args.with_work or args.work_offset:
                    from .agenda import with_open_work

                    result = with_open_work(
                        archive,
                        result,
                        selected=args.course is not None,
                        zone=args.zone,
                        offset=args.work_offset,
                    )
                dump(result)
            return 0
        if args.cmd == "agenda":
            from .agenda import agenda

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    agenda(
                        archive,
                        start_date=args.start,
                        days=args.days,
                        view=args.view,
                        zone=args.zone,
                        offset=args.offset,
                        limit=args.limit,
                    )
                )
            return 0
        if args.cmd == "changes":
            from .changes import recent_changes

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    recent_changes(
                        archive,
                        hours=args.hours,
                        source=args.source,
                        offset=args.offset,
                        limit=args.limit,
                    )
                )
            return 0
        if args.cmd == "checklist":
            from .study import checklist

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(checklist(archive, args.id))
            return 0
        if args.cmd == "browse-lms":
            from .catalog import browse

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    browse(
                        archive,
                        args.course,
                        args.topic,
                        args.lesson,
                        view=args.view,
                        query=args.query,
                        phrase=args.phrase,
                        whole_numbers=args.whole_numbers,
                        file_type=args.file_type,
                        name_only=args.name_only,
                        added_first=args.added_first,
                        offset=args.offset,
                        limit=args.limit,
                    )
                )
            return 0
        if args.cmd == "browse-time":
            from .time_chats import browse_time

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    browse_time(
                        archive,
                        chat_record=args.chat_record,
                        category=args.category,
                        query=args.query,
                        phrase=args.phrase,
                        whole_numbers=args.whole_numbers,
                        file_type=args.file_type,
                        name_only=args.name_only,
                        added_first=args.added_first,
                        files_only=args.files_only,
                        offset=args.offset,
                        limit=args.limit,
                    )
                )
            return 0
        if args.cmd == "review-messages":
            from .message_review import review_messages

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    review_messages(
                        archive, args.hours, args.source, args.offset, args.limit
                    )
                )
            return 0
        if args.cmd == "time-thread":
            from .discussion import thread_page

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                dump(
                    thread_page(
                        archive,
                        args.id,
                        args.offset,
                        args.limit,
                        nearby=args.nearby,
                        before=args.before,
                        after=args.after,
                    )
                )
            return 0
        if args.cmd in ("entry", "open-original"):
            from .entry import entry_details, open_original

            archive = Archive(readonly=True)
            with contextlib.closing(archive.db):
                if args.cmd == "entry":
                    dump(entry_details(archive, args.id))
                else:
                    open_original(archive, args.id, folder=args.folder)
            return 0
        if args.cmd in ("drafts", "review-draft"):
            from . import drafts

            dump(drafts.pending() if args.cmd == "drafts" else drafts.review(args.id))
            return 0
        reads = {"status", "gaps", "search", "read", "related", "brief"}
        emit = print_progress if getattr(args, "progress_json", False) else None
        # Advertise Stop before the first potentially long local upgrade.
        # Existing --progress-json clients still receive the same source plan.
        with contextlib.ExitStack() as stack:
            stack.enter_context(desktop_control(emit))
            prepare = (
                emit if os.environ.get("CU_BRIEF_ARCHIVE_PROGRESS") == "1" else None
            )
            a = Archive.for_query() if args.cmd in reads else Archive(prepare=prepare)
            stack.callback(a.db.close)
            if args.cmd == "refresh-assignment":
                return 0 if refresh_assignment(a, args.id, args.content, emit) else 2
            checks = {
                "check-day": check_day,
                "check-deadlines": check_deadlines,
                "check-scores": check_scores,
            }
            if args.cmd in checks:
                return 0 if checks[args.cmd](a, emit) else 2
            if args.cmd == "sync-thread":
                result = sync_thread(a, args.post_id)
                dump(result)
                return 2 if result["issues"] else 0
            if args.cmd == "retry-time":
                return 0 if retry_time(a, wait=args.wait) else 2
            if args.cmd in ("save-files", "retry-files"):
                retry = args.cmd == "retry-files"
                results, ok = file_jobs(
                    a,
                    args.source,
                    retry=retry,
                    limit=None if retry else args.limit,
                    wait=not retry and args.wait,
                    report=None if retry else dump,
                )
                if retry:
                    dump(results)
                return 0 if ok else 2
            if args.cmd == "sync":
                if args.saved_files:
                    return (
                        0
                        if parse_saved(a, args.source, args.content or "all", emit)
                        else 2
                    )
                return (
                    0
                    if sync(
                        a,
                        args.source,
                        args.full,
                        progress=emit,
                        new_only=args.new_only,
                        content=args.content,
                    )
                    else 2
                )
            if args.cmd == "run":
                return 0 if job(a, args) else 2
            if args.cmd == "watch":
                while True:
                    try:
                        job(a, args)
                    except Exception as exc:  # noqa: BLE001 - a failed run must not stop watch
                        print(reason(exc), file=sys.stderr, flush=True)
                    time.sleep(args.every_minutes * 60)
            elif args.cmd == "status":
                dump(a.status())
            elif args.cmd == "gaps":
                dump(
                    [
                        dict(r)
                        for r in a.db.execute(
                            f"""SELECT id,source,title,url,coverage,substr(body,-350) detail
                     FROM records r WHERE {VISIBLE_RECORD} AND coverage NOT IN ('text','directory')
                     ORDER BY source,id LIMIT 100 OFFSET ?""",
                            (max(0, args.offset),),
                        )
                    ]
                )
            elif args.cmd == "search":
                dump(
                    a.search(
                        args.query,
                        args.source,
                        args.channel,
                        args.offset,
                        args.limit,
                        files_only=args.files_only,
                        phrase=args.phrase,
                        whole_numbers=args.whole_numbers,
                        file_type=args.file_type,
                        name_only=args.name_only,
                        added_first=args.added_first,
                    )
                )
            elif args.cmd == "read":
                dump(a.read(args.id, args.offset))
            elif args.cmd == "related":
                dump(a.related(args.id, args.offset))
            elif args.cmd == "brief":
                from .attention import brief

                report = brief(a, args.days)
                if args.save:
                    atomic_text(a.folder / "brief.md", report)
                    print(a.folder / "brief.md")
                else:
                    print(report, end="")
        return 0
    except (KeyboardInterrupt, StopRequested):
        return 130
    except Exception as exc:  # noqa: BLE001 - redact errors at the CLI boundary
        print(reason(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
