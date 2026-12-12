"""Entry points for sign-in, sync, local briefs, scheduled jobs and AI clients."""

import argparse
import contextlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from .archive import VISIBLE_RECORD, Archive
from .attention import brief
from .auth import connect
from .common import SOURCES, reason
from .jobs import file_jobs, parse_saved, retry_time, sync, sync_thread
from .sync_modes import PROFILES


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


def arguments():
    parser = argparse.ArgumentParser(
        prog="cu-brief", description="Sync and search your Central University archive."
    )
    cmd = parser.add_subparsers(dest="cmd", required=True)
    p = cmd.add_parser("connect", help="Sign in locally, using the desktop keyring")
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
    p = cmd.add_parser("gaps", help="List records with incomplete extraction")
    p.add_argument("--offset", type=int, default=0)
    p = cmd.add_parser("search", help="Search the complete archive, or browse by date")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--source", choices=SOURCES, default="")
    p.add_argument("--channel", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=bounded(1, 200), default=30)
    p = cmd.add_parser(
        "entry", help="Read dashboard entry contents and attachment availability"
    )
    p.add_argument("id", type=int)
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
        if args.cmd == "check-connections":
            from .auth import account_status

            dump(account_status())
            return 0
        if args.cmd == "connect":
            connect(args.source)
            return 0
        if args.cmd == "mcp":
            from .agent import register_draft_tools, server

            if args.drafts:
                register_draft_tools(args.drafts)
            server.run(transport="stdio")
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
        a = Archive.for_query() if args.cmd in reads else Archive()
        with contextlib.closing(a.db):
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
                emit = print_progress if args.progress_json else None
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
                        args.query, args.source, args.channel, args.offset, args.limit
                    )
                )
            elif args.cmd == "read":
                dump(a.read(args.id, args.offset))
            elif args.cmd == "related":
                dump(a.related(args.id, args.offset))
            elif args.cmd == "brief":
                report = brief(a, args.days)
                if args.save:
                    atomic_text(a.folder / "brief.md", report)
                    print(a.folder / "brief.md")
                else:
                    print(report, end="")
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - redact errors at the CLI boundary
        print(reason(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
