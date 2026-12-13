"""Read the CU LMS course tree, student work, files, timetable and performance."""

import hashlib
from contextlib import contextmanager, nullcontext

from ..common import LMS_HOSTS, Api, Problem, SessionExpired, checked, render
from ..extract import attachment
from ..file_io import download_batch, download_session
from ..library import share_original
from ..progress import StopRequested, checkpoint, track
from ..read_ahead import pairs, read_ahead
from ..sync_modes import known, pending_downloads
from . import lms_scores
from .lms_work import Assignment, inventory, save_check, task_id

ROOT = "/api/micro-lms"
PAGE = 200


def rows(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for k in ("items", "content", "data", "results", "comments", "tasks"):
            if isinstance(value.get(k), list):
                return value[k]
    raise Problem("Unexpected LMS collection shape")


def _first_pages(items, start, route, *, paired=True):
    """Only the first page is prefetched. Validate and paginate on the owner."""
    if start is None:
        for item in items:
            yield item, None
        return

    def prepare(item):
        return start(ROOT + route(item), offset=0, limit=PAGE)

    if paired:
        yield from pairs(items, prepare)
    else:
        # A full pass has a second independent GET for each task's detail.
        for item in items:
            yield item, prepare(item)


def listing(api, path, limit=PAGE, *, pending=None):
    offset, seen = 0, set()
    while True:
        response = (
            pending.result()
            if offset == 0 and pending is not None
            else api.json(ROOT + path, offset=offset, limit=limit)
        )
        items = rows(response)
        total = (
            (response.get("paging") or {}).get("totalCount")
            if isinstance(response, dict)
            else None
        )
        if not items:
            if total is not None and offset < int(total):
                raise Problem("LMS collection ended before its reported total")
            break
        keys = {
            ("id", str(item["id"]))
            if item.get("id") is not None
            else ("row", repr(item))
            for item in items
        }
        if keys & seen or len(keys) != len(items):
            raise Problem("LMS repeated entries before the collection was complete")
        seen.update(keys)
        yield from items
        offset += len(items)
        if (total is not None and offset >= int(total)) or (
            total is None and len(items) < limit
        ):
            break


def files(obj):
    if isinstance(obj, dict):
        if obj.get("filename") and obj.get("version") is not None:
            yield obj
        for item in obj.values():
            yield from files(item)
    elif isinstance(obj, list):
        for item in obj:
            yield from files(item)


@contextmanager
def file_response(api, file):
    signed = api.json(
        ROOT + "/content/download-link",
        filename=file["filename"],
        version=file["version"],
    )["url"]
    with (
        download_session(signed) as unauthenticated,
        unauthenticated.get(
            signed, stream=True, timeout=(12, 90), allow_redirects=False
        ) as response,
    ):
        yield checked(response)


def file_name(file):
    return file.get("name") or file["filename"].rsplit("/", 1)[-1]


def file_key(key, file):
    fid = hashlib.sha256(file["filename"].encode()).hexdigest()[:32]
    return key + "/file/" + fid


def _reuse_file(scan, scope, key, version, name, channel):
    # The download endpoint identifies a file by its full path and version.
    # file_key stores the digest of that path after the parent-specific prefix.
    if not str(version):
        return None, None
    matches = scan.db.execute(
        """SELECT scope,key,title,coverage,state,body,
                  CASE WHEN coverage='unparsed' THEN body END AS diagnostic
           FROM records WHERE source='lms' AND kind='attachment'
             AND substr(key,-38)=? AND version=? AND (scope!=? OR key!=?)""",
        (key[-38:], str(version), scope, key),
    )
    for row in matches:
        saved = share_original(
            scan.archive, "lms", scope, key, version, name, channel, row
        )
        if saved:
            return saved, row
    return None, None


def reserve_file(scan, scope, key, file, url, channel):
    """Keep an unfinished transfer discoverable without overwriting an earlier copy."""
    ref = file_key(key, file)
    if not scan.db.execute(
        "SELECT 1 FROM records WHERE source='lms' AND scope=? AND key=?",
        (scope, ref),
    ).fetchone():
        scan.put(
            scope,
            ref,
            "attachment",
            file_name(file),
            url=url,
            parent=key,
            channel=channel,
            version=file["version"],
            coverage="pending",
        )


def store_files(scan, api, scope, key, obj, url, channel):
    remaining = files(obj)
    for f in remaining:
        try:
            store_file(scan, api, scope, key, f, url, channel)
        except (StopRequested, SessionExpired, KeyboardInterrupt):
            # The task/comment may already be visible as complete. Make both
            # the current file and unvisited siblings retryable on append.
            reserve_file(scan, scope, key, f, url, channel)
            for other in remaining:
                reserve_file(scan, scope, key, other, url, channel)
            raise


def store_file(scan, api, scope, key, f, url, channel):
    name = file_name(f)
    ref = file_key(key, f)
    version = f["version"]
    attachment(
        scan,
        scope,
        ref,
        version,
        name,
        url,
        lambda file=f: file_response(api, file),
        channel=channel,
        parent=key,
        reuse=lambda ref=ref, version=version, name=name: _reuse_file(
            scan, scope, ref, version, name, channel
        ),
    )


def material_record(scan, scope, parent, item, url, name, title):
    key = parent + "/" + str(item["id"])
    if not known(scan, scope, key):
        scan.put(
            scope,
            key,
            "material",
            item.get("name") or title,
            render(item),
            url,
            channel=name,
            parent=parent,
            published=item.get("publishedAt"),
            coverage="partial" if item.get("videoId") else "text",
        )
    return key


def comment_record(scan, item, i, comment):
    key = "comment/" + str(comment.get("id", i))
    if known(scan, item.scope, key) and not pending_downloads(scan, item.scope, key):
        return None
    scan.put(
        item.scope,
        key,
        "comment",
        item.title,
        render(comment),
        item.url,
        channel=item.channel,
        parent="task",
        published=comment.get("createdAt") or comment.get("created"),
    )
    return key


def collect_course(scan, api, c, task_links, *, ahead=None):
    cid = int(c["id"])
    scope = f"course/{cid}"
    base = api.base + f"/learn/courses/view/actual/{cid}"
    name = c.get("name", str(cid))
    initial = scan.problem_count
    if not known(scan, scope, scope):
        scan.put(scope, scope, "course", name, render(c), base, channel=name)
    for endpoint in ("", "/exercises"):
        if known(scan, scope, "details" + endpoint):
            continue
        with scan.guard(scope + endpoint):
            data = api.json(ROOT + f"/courses/{cid}" + endpoint)
            scan.put(
                scope,
                "details" + endpoint,
                "course information",
                name + " " + (endpoint.strip("/") or "details"),
                render(data),
                base,
                channel=name,
            )
    grades = [
        path
        for path in (lms_scores.PERFORMANCE, lms_scores.ACTIVITIES)
        if not known(scan, scope, "details" + path)
    ]
    if grades:
        with scan.guard(scope + lms_scores.PERFORMANCE):
            update = lms_scores.load_course(
                scan, api, ahead, ROOT, cid, name, grades, strict=False
            )
            with scan.db:
                scan.db.execute("BEGIN IMMEDIATE")
                lms_scores.store_course(scan, update)
    overview = api.json(ROOT + f"/courses/{cid}/overview")
    for theme in overview["themes"]:
        tid = int(theme["id"])
        theme_url = base + f"/themes/{tid}"
        theme_key = f"theme/{tid}"
        if not known(scan, scope, theme_key):
            with scan.guard(scope + "/" + theme_key):
                detail = api.json(ROOT + f"/themes/{tid}")
                scan.put(
                    scope,
                    theme_key,
                    "theme",
                    theme.get("name", name),
                    render(detail),
                    theme_url,
                    channel=name,
                )
        lessons = _first_pages(
            theme["longreads"],
            ahead,
            lambda item: f"/longreads/{int(item['id'])}/materials",
        )
        for lesson, pending in lessons:
            lid = int(lesson["id"])
            key = f"lesson/{lid}"
            url = theme_url + f"/longreads/{lid}"
            title = lesson.get("name", name)
            with scan.guard(scope + "/" + key):
                if not known(scan, scope, key):
                    scan.put(
                        scope,
                        key,
                        "lesson",
                        title,
                        render(lesson),
                        url,
                        channel=name,
                        parent=theme_key,
                        published=lesson.get("publishedAt"),
                    )
                for item in listing(
                    api, f"/longreads/{lid}/materials", pending=pending
                ):
                    task = item.get("taskId") or (item.get("task") or {}).get("id")
                    if task:
                        task_links[int(task)] = (url, name)
                    mid = material_record(scan, scope, key, item, url, name, title)
                    store_files(scan, api, scope, mid, item, url, name)
            scan.db.commit()
    if scan.problem_count == initial:
        scan.complete(scope)


def _index(items):
    result = {}
    for item in items:
        tid = task_id(item.get("id"))
        if tid in result:
            raise Problem("LMS task feed repeated a task")
        result[tid] = item
    return result


def _deadlines(response):
    items = rows(response)
    if len(items) >= 10000:
        raise Problem("LMS deadline feed reached its 10000-item response limit")
    if isinstance(response, dict):
        total = (response.get("paging") or {}).get("totalCount")
        if total is not None and int(total) != len(items):
            raise Problem("LMS deadline feed did not match its reported total")
    return _index(items)


def _feeds(api, ahead, guard=nullcontext):
    """Two independent reads. Full imports can keep a single usable feed.

    Date checks need both responses, so their default guard propagates errors.
    """
    tasks, deadlines = {}, {}
    pending = None
    if ahead:
        with guard("deadlines"):
            pending = ahead(ROOT + "/deadlines", limit=10000)
    with guard("student tasks"):
        tasks = _index(listing(api, "/tasks/student", limit=1000))
    if pending is not None or not ahead:
        with guard("deadlines"):
            response = (
                pending.result()
                if pending is not None
                else api.json(ROOT + "/deadlines", limit=10000)
            )
            deadlines = _deadlines(response)
    return tasks, deadlines


def collect_work(scan, api, task_links, *, ahead=None):
    initial = scan.problem_count
    tasks, deadlines = _feeds(api, ahead, scan.guard)
    feed_ids = tasks.keys() | deadlines.keys()
    checked = feed_ids | task_links.keys()
    ids = sorted(checked)
    previous_tasks = inventory(scan.db) if scan.new_only else {}
    changed = 0
    batches = _first_pages(
        ids, ahead, lambda taskid: f"/tasks/{taskid}/comments", paired=scan.new_only
    )
    for taskid, pending in track("tasks", batches, total=len(ids)):
        scope = f"task/{taskid}"
        with scan.guard(scope):
            previous = scan.problem_count
            item = Assignment.from_feed(
                api.base,
                taskid,
                tasks.get(taskid, {}),
                deadlines.get(taskid, {}),
                task_links.get(taskid),
            )
            url, name = item.url, item.channel
            if not known(scan, scope, "task") or pending_downloads(scan, scope, "task"):
                if (
                    not scan.new_only
                    and not scan.db.execute(
                        "SELECT 1 FROM records WHERE source='lms' AND scope=? AND key='task'",
                        (scope,),
                    ).fetchone()
                ):
                    item.write(scan)
                detail = api.json(ROOT + f"/tasks/{taskid}")
                item.write(scan, detail)
                store_files(scan, api, scope, "task", detail, url, name)
            if (
                taskid in feed_ids
                and taskid in previous_tasks
                and previous_tasks[taskid]["coverage"] != "partial"
                and item.changed(previous_tasks[taskid])
            ):
                changed += 1
            for i, comment in enumerate(
                listing(api, f"/tasks/{taskid}/comments", pending=pending)
            ):
                if key := comment_record(scan, item, i, comment):
                    store_files(scan, api, scope, key, comment, url, name)
            if previous == scan.problem_count:
                scan.complete(scope)
    if scan.problem_count == initial:
        save_check(
            scan.db,
            feed_ids if scan.new_only else checked,
            changed=changed,
            previous=previous_tasks,
        )
    return checked


def _client(creds):
    if creds["base"] not in {"https://" + h for h in LMS_HOSTS}:
        raise Problem("Unrecognized LMS origin")
    return Api(creds["base"], creds)


def _pending_files(scan, scope, detail):
    return any(
        not scan.db.execute(
            """SELECT 1 FROM records WHERE source='lms' AND scope=? AND key=?
               AND version=? AND kind='attachment'""",
            (scope, file_key("task", file), str(file["version"])),
        ).fetchone()
        for file in files(detail)
    )


def _revisions(api, ahead, changed):
    """Reuse the second feed session for changed existing tasks only."""
    batches = pairs(changed, lambda item: ahead(ROOT + f"/tasks/{item.id}"))
    for item, pending in track("revisions", batches, total=len(changed)):
        detail = (
            pending.result()
            if pending is not None
            else api.json(ROOT + f"/tasks/{item.id}")
        )
        checkpoint()
        if (
            not isinstance(detail, dict)
            or str(detail.get("id")) != str(item.id)
            or not isinstance(detail.get("state"), str)
            or not detail["state"]
            or not isinstance(detail.get("exercise"), dict)
            or not detail["exercise"].get("name")
        ):
            raise Problem("Unexpected LMS task detail")
        yield item, detail


def check_deadlines(scan, creds):
    """Fetch feed changes first. Write only once, without reconciling any scope."""
    api = _client(creds)
    try:
        with read_ahead(lambda: _client(creds)) as ahead:
            tasks, deadlines = _feeds(api, ahead)
            ids = tasks.keys() | deadlines.keys()
            previous = inventory(scan.db)
            updates, changed = [], []
            for tid in track("tasks", sorted(ids)):
                old = previous.get(tid)
                link = (old["url"], old["channel"]) if old and old["url"] else None
                item = Assignment.from_feed(
                    api.base, tid, tasks.get(tid, {}), deadlines.get(tid, {}), link
                )
                item.validate()
                if not old:
                    # An ordinary append fills in instructions, comments,
                    # canonical links and files on the same record ID.
                    updates.append((item, None, False))
                elif item.changed(old):
                    changed.append(item)
            for item, detail in _revisions(api, ahead, changed):
                pending = previous[item.id]["coverage"] == "partial" or _pending_files(
                    scan, item.scope, detail
                )
                updates.append((item, detail, pending))
    finally:
        api.http.close()

    checkpoint()
    with scan.db:
        scan.db.execute("BEGIN IMMEDIATE")
        for item, detail, pending in updates:
            checkpoint()
            item.write(scan, detail, pending=pending)
        missing = save_check(scan.db, ids, previous=previous)
        checkpoint()
    return len(updates), missing


@download_batch()
def sync(scan, creds, full=False):
    api = _client(creds)
    try:
        links = {}
        courses = []
        with scan.guard("course directory"):
            courses = list(listing(api, "/courses/student"))
        with read_ahead(lambda: Api(creds["base"], creds)) as ahead:
            for course in track("courses", courses):
                with scan.guard("course/" + str(course["id"])):
                    collect_course(scan, api, course, links, ahead=ahead)
            work = collect_work(scan, api, links, ahead=ahead)
        if not scan.problem_count and not getattr(scan, "new_only", False):
            scopes = {f"course/{c['id']}" for c in courses} | {
                f"task/{i}" for i in work
            }
            for (scope,) in list(
                scan.db.execute(
                    "SELECT DISTINCT scope FROM records WHERE source='lms' AND (scope LIKE 'task/%' OR scope LIKE 'course/%')"
                )
            ):
                if scope not in scopes:
                    scan.complete(scope)
        for path in ("/students/me/timetables", "/performance/student", "/students/me"):
            if known(scan, path, path):
                continue
            with scan.guard(path):
                data = api.json(ROOT + path)
                body, version = lms_scores.prepare(scan.db, path, path, data)
                scan.put(
                    path,
                    path,
                    "student information",
                    path.rsplit("/", 1)[-1],
                    body,
                    api.base + "/learn",
                    channel="LMS",
                    version=version,
                )
                scan.complete(path)
    finally:
        api.http.close()
