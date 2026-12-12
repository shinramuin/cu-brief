"""Read the CU LMS course tree, student work, files, timetable and performance."""

import hashlib
from contextlib import contextmanager
from urllib.parse import urlsplit

from ..common import LMS_HOSTS, Api, Problem, checked, render, session
from ..extract import attachment
from ..sync_modes import known, pending_downloads

ROOT = "/api/micro-lms"


def rows(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for k in ("items", "content", "data", "results", "comments", "tasks"):
            if isinstance(value.get(k), list):
                return value[k]
    raise Problem("Unexpected LMS collection shape")


def listing(api, path, limit=200):
    offset, seen = 0, set()
    while True:
        response = api.json(ROOT + path, offset=offset, limit=limit)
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
    if urlsplit(signed).scheme != "https":
        raise Problem("LMS returned an invalid download link")
    with (
        session() as unauthenticated,
        checked(
            unauthenticated.get(
                signed, stream=True, timeout=(12, 90), allow_redirects=False
            )
        ) as response,
    ):
        yield response


def store_files(scan, api, scope, key, obj, url, channel):
    for f in files(obj):
        name = f.get("name") or f["filename"].rsplit("/", 1)[-1]
        fid = hashlib.sha256(f["filename"].encode()).hexdigest()[:32]
        attachment(
            scan,
            scope,
            key + "/file/" + fid,
            f["version"],
            name,
            url,
            lambda file=f: file_response(api, file),
            channel=channel,
            parent=key,
        )


def collect_course(scan, api, c, task_links):
    cid = int(c["id"])
    scope = f"course/{cid}"
    base = api.base + f"/learn/courses/view/actual/{cid}"
    name = c.get("name", str(cid))
    initial = scan.problem_count
    if not known(scan, scope, scope):
        scan.put(scope, scope, "course", name, render(c), base, channel=name)
    for endpoint in ("", "/student-performance", "/exercises", "/activities"):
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
        for lesson in theme["longreads"]:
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
                for item in listing(api, f"/longreads/{lid}/materials"):
                    mid = key + "/" + str(item["id"])
                    task = item.get("taskId") or (item.get("task") or {}).get("id")
                    if task:
                        task_links[int(task)] = (url, name)
                    if known(scan, scope, mid):
                        store_files(scan, api, scope, mid, item, url, name)
                        continue
                    scan.put(
                        scope,
                        mid,
                        "material",
                        item.get("name") or title,
                        render(item),
                        url,
                        channel=name,
                        parent=key,
                        published=item.get("publishedAt"),
                        coverage="partial" if item.get("videoId") else "text",
                    )
                    store_files(scan, api, scope, mid, item, url, name)
            scan.db.commit()
    if scan.problem_count == initial:
        scan.complete(scope)


def collect_work(scan, api, task_links):
    tasks, deadlines = {}, {}
    with scan.guard("student tasks"):
        for t in listing(api, "/tasks/student", limit=1000):
            tasks[int(t["id"])] = t
    with scan.guard("deadlines"):
        items = rows(api.json(ROOT + "/deadlines", limit=10000))
        for d in items:
            if d.get("id") is not None:
                deadlines[int(d["id"])] = d
        if len(items) >= 10000:
            raise Problem("LMS deadline feed reached its 10000-item response limit")
    for taskid in sorted(tasks.keys() | deadlines.keys() | task_links.keys()):
        scope = f"task/{taskid}"
        with scan.guard(scope):
            previous = scan.problem_count
            task, d = tasks.get(taskid, {}), deadlines.get(taskid, {})

            def entity(key, task=task, d=d):
                return task.get(key) or d.get(key) or {}

            course, exercise, lesson = (
                entity("course"),
                entity("exercise"),
                entity("longread"),
            )
            course_name = course.get("name", "")
            fallback = api.base + (
                "/learn/longreads/" + str(lesson["id"])
                if lesson.get("id")
                else "/learn/tasks"
            )
            url, name = task_links.get(taskid, (fallback, course_name))
            title = exercise.get("name") or task.get("name") or f"Assignment {taskid}"
            state = (
                "archived"
                if course.get("isArchived")
                else task.get("state") or d.get("state", "")
            )
            due = d.get("deadline") or task.get("deadline") or exercise.get("deadline")
            if not known(scan, scope, "task") or pending_downloads(scan, scope, "task"):
                if (
                    not getattr(scan, "new_only", False)
                    and not scan.db.execute(
                        "SELECT 1 FROM records WHERE source='lms' AND scope=? AND key='task'",
                        (scope,),
                    ).fetchone()
                ):
                    scan.put(
                        scope,
                        "task",
                        "assignment",
                        title,
                        render({"task": task, "deadline": d}),
                        url,
                        channel=name,
                        due=due,
                        state=state,
                        coverage="partial",
                    )
                detail = api.json(ROOT + f"/tasks/{taskid}")
                if not isinstance(detail, dict) or (
                    "id" in detail and str(detail["id"]) != str(taskid)
                ):
                    raise Problem("Unexpected LMS task detail")
                ex = detail.get("exercise") or exercise
                if (detail.get("course") or {}).get("isArchived"):
                    state = "archived"
                elif state != "archived":
                    state = detail.get("state") or state
                scan.put(
                    scope,
                    "task",
                    "assignment",
                    ex.get("name") or title,
                    render({"task": detail, "listing": task, "deadline": d}),
                    url,
                    channel=name,
                    due=due or detail.get("deadline") or ex.get("deadline"),
                    state=state,
                )
                store_files(scan, api, scope, "task", detail, url, name)
            for i, comment in enumerate(listing(api, f"/tasks/{taskid}/comments")):
                key = "comment/" + str(comment.get("id", i))
                if known(scan, scope, key) and not pending_downloads(scan, scope, key):
                    continue
                scan.put(
                    scope,
                    key,
                    "comment",
                    title,
                    render(comment),
                    url,
                    channel=name,
                    parent="task",
                    published=comment.get("createdAt") or comment.get("created"),
                )
                store_files(scan, api, scope, key, comment, url, name)
            if previous == scan.problem_count:
                scan.complete(scope)
    return tasks.keys() | deadlines.keys() | task_links.keys()


def sync(scan, creds, full=False):
    if urlsplit(creds["base"]).hostname not in LMS_HOSTS:
        raise Problem("Unrecognized LMS origin")
    api = Api(creds["base"], creds)
    try:
        links = {}
        courses = []
        with scan.guard("course directory"):
            courses = list(listing(api, "/courses/student"))
        for course in courses:
            with scan.guard("course/" + str(course["id"])):
                collect_course(scan, api, course, links)
        work = collect_work(scan, api, links)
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
                scan.put(
                    path,
                    path,
                    "student information",
                    path.rsplit("/", 1)[-1],
                    render(data),
                    api.base + "/learn",
                    channel="LMS",
                )
                scan.complete(path)
    finally:
        api.http.close()
