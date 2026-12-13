"""Read-only course, topic and lesson navigation over saved LMS records."""

import re
from typing import Literal, get_args

from .common import Problem, record_number
from .file_filters import extensions, matching_ids
from .submission_evidence import assignment_location

View = Literal["auto", "records", "assignments", "files", "materials"]
KINDS = {
    "assignments": {"assignment"},
    "files": {"attachment", "linked attachment", "archived attachment"},
    "materials": {"material"},
}
FIELDS = ("course_id", "topic_id", "lesson_id")


def _number(text):
    if text and len(text) <= 19 and text.isascii() and text.isdecimal():
        return int(text) or None


def _part(value, prefix):
    if value.startswith(prefix):
        return _number(value[len(prefix) :].partition("/")[0])


def _ids(path):
    return dict(zip(FIELDS, path))


def record_path(archive, row):
    """Resolve the nearest available folder without scanning a whole course."""
    scope, key = row["scope"], row["key"]
    task_scope = scope.startswith("task/") and _number(scope[5:])
    if task_scope:
        task = (
            row
            if row["kind"] == "assignment" and key == "task"
            else archive.db.execute(
                """SELECT substr(body,1,8192) body FROM records
               WHERE source='lms' AND scope=? AND key='task' AND kind='assignment'""",
                (scope,),
            ).fetchone()
        )
        if not task:
            return None
        cid, lid, _ = assignment_location({"body": task["body"][:8192]})
        course, lesson, topic = _number(cid), _number(lid), None
    elif scope.startswith("course/"):
        course, lesson, topic = (
            _number(scope[7:]),
            _part(key, "lesson/"),
            _part(key, "theme/"),
        )
    else:
        return None
    if not course:
        return None
    scope = f"course/{course}"
    if (
        not task_scope
        and not archive.db.execute(
            "SELECT 1 FROM records WHERE source='lms' AND scope=? AND key=? AND kind='course'",
            (scope, scope),
        ).fetchone()
    ):
        return None
    if lesson:
        parent = archive.db.execute(
            """SELECT parent FROM records WHERE source='lms' AND scope=?
               AND key=? AND kind='lesson'""",
            (scope, f"lesson/{lesson}"),
        ).fetchone()
        topic = _part(parent[0], "theme/") if parent else None
    if (
        topic
        and archive.db.execute(
            """SELECT 1 FROM records WHERE source='lms' AND scope=?
           AND key=? AND kind='theme'""",
            (scope, f"theme/{topic}"),
        ).fetchone()
    ):
        return _ids((course, topic, lesson) if lesson else (course, topic))
    return _ids((course,))


def _outline(db):
    """Match desktop catalog routing. Do not fetch attachment bodies here."""
    rows = db.execute(
        """SELECT id,scope,key,kind,
                  CASE WHEN kind='lesson' THEN parent END AS parent,
                  CASE WHEN kind IN ('course','theme','lesson') THEN title
                       WHEN kind='assignment' THEN channel END AS title,
                  CASE WHEN kind='assignment' AND key='task' THEN substr(body,1,8192) END AS body
           FROM records WHERE source='lms' AND (scope GLOB 'course/*' OR scope GLOB 'task/*')"""
    )
    nodes, tasks, lessons, members = {}, {}, {}, {}
    pending = []
    for row in rows:
        scope, key, kind = row["scope"], row["key"], row["kind"]
        if scope.startswith("task/"):
            if not _number(scope[5:]):
                continue
            if row["body"]:
                cid, lid, _ = assignment_location(row)
                if course := _number(cid):
                    tasks[scope] = course, _number(lid)
                    # Some archived assignments have no active course record.
                    nodes.setdefault((course,), (None, row["title"]))
            pending.append((row["id"], kind, scope, None))
            continue
        if not (course := _number(scope[7:])):
            continue
        topic = _part(key, "theme/")
        lesson = _part(key, "lesson/")
        if kind == "course" and key == scope:
            nodes[(course,)] = (row["id"], row["title"])
        elif kind == "theme" and topic:
            nodes[(course, topic)] = (row["id"], row["title"])
        elif kind == "lesson" and lesson and (parent := _part(row["parent"], "theme/")):
            lessons[course, lesson] = parent
            nodes[(course, parent, lesson)] = (row["id"], row["title"])
        if topic:
            members[row["id"]] = ((course, topic), kind)
        else:
            pending.append((row["id"], kind, course, lesson))

    # File and comment IDs can precede their parent after a partial refresh.
    for rid, kind, owner, lesson in pending:
        if isinstance(owner, str):
            if owner not in tasks:
                continue
            owner, lesson = tasks[owner]
        topic = lessons.get((owner, lesson))
        path = (owner, topic, lesson) if topic else (owner,)
        members[rid] = (path, kind)

    folders = {
        path: dict(
            _ids(path), record_id=rid, title=title, records=0, files=0, assignments=0
        )
        for path, (rid, title) in nodes.items()
    }
    for path, kind in members.values():
        for level in range(1, len(path) + 1):
            if node := folders.get(path[:level]):
                node["records"] += 1
                node["assignments"] += kind == "assignment"
                node["files"] += kind in KINDS["files"]
    return folders, members, lessons


def browse(
    archive,
    course_id=0,
    topic_id=0,
    lesson_id=0,
    *,
    view: View = "auto",
    query="",
    phrase=False,
    whole_numbers=False,
    file_type="all",
    name_only=False,
    added_first=False,
    offset=0,
    limit=20,
):
    values = (course_id, topic_id, lesson_id)
    if any(type(n) is not int or not 0 <= n < 2**63 for n in values):
        raise Problem("Invalid LMS identifier")
    if (lesson_id or topic_id) and not course_id:
        raise Problem("Specify the LMS course ID")
    if (
        type(phrase) is not bool
        or type(whole_numbers) is not bool
        or type(added_first) is not bool
        or not (1 <= limit <= 50 and 0 <= offset < 2**31)
        or view not in get_args(View)
    ):
        raise Problem("Invalid directory view or page")
    suffixes = extensions(file_type, name_only)
    if name_only or suffixes:
        if view not in ("auto", "files", "records"):
            raise Problem("File filters require the files view")
        view = "files"
    query = query.strip()
    if len(query) > 320 or len(re.findall(r"[^\W_]+", query)) > 32:
        raise Problem("Search accepts up to 320 characters and 32 words")
    folders, members, lessons = _outline(archive.db)
    if lesson_id and not topic_id:
        topic_id = lessons.get((course_id, lesson_id))
        if not topic_id:
            raise Problem("Lesson not found in this course")
    path = tuple(i for i in (course_id, topic_id, lesson_id) if i)
    trail = []
    for depth in range(1, len(path) + 1):
        part = folders.get(path[:depth])
        if not part:
            raise Problem("Section not found in this archive")
        trail.append(part)
    page = {"offset": offset, "path": trail}
    if view == "auto" and not query and not added_first:
        children = [node for key, node in folders.items() if key[:-1] == path]
        if children or not path:
            if not path:
                children.sort(
                    key=lambda n: (
                        n["record_id"] is None,
                        n["title"].lower(),
                        n["course_id"],
                    )
                )
            else:
                children.sort(key=lambda n: n["record_id"])
            items = children[offset : offset + limit + 1]
            page.update(
                view=("courses", "topics", "lessons")[len(path)], total=len(children)
            )
            return _page(page, items, limit)
    kinds = KINDS.get(view)
    chosen = [
        rid
        for rid, (location, kind) in members.items()
        if location[: len(path)] == path and (not kinds or kind in kinds)
    ]
    target = record_number(query)
    if target is not None:
        chosen = [target] if target in chosen else []
        query = ""
    if not query:
        chosen = matching_ids(archive.db, chosen, suffixes)
        page["total"] = len(chosen)
    page["view"] = "records" if view == "auto" else view
    records = archive.search(
        query,
        source="lms",
        offset=offset,
        limit=limit + 1,
        record_ids=chosen,
        phrase=phrase,
        whole_numbers=whole_numbers,
        name_only=name_only,
        added_first=added_first,
        file_type=file_type if query else "all",
    )
    fields = ("id", "kind", "title", "due", "state", "coverage", "url")
    if query:
        fields += ("excerpt",)
    items = [
        {**_ids(members[row["id"]][0]), **{k: row[k] for k in fields}}
        for row in records
    ]
    return _page(page, items, limit)


def _page(meta, items, limit):
    return {
        **meta,
        "items": items[:limit],
        "next_offset": meta["offset"] + limit if len(items) > limit else None,
    }
