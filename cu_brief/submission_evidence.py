"""Find archived evidence attached to a specific personal LMS assignment."""

import hashlib
import re
from datetime import datetime
from urllib.parse import urlsplit

from .common import LMS_HOSTS, stamp


def _instant(value):
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return value


def _value(body, name):
    match = re.search(r"^" + re.escape(name) + r": (.+)$", body, re.MULTILINE)
    return match[1].strip() if match else None


def _entity(body, name):
    match = re.search(r"^" + name + r": id: (\d+)$", body, re.MULTILINE)
    return match[1] if match else None


def _file(row):
    return {"record_id": row["id"], "title": row["title"]}


def _linked_messages(archive, task_id, course_id, lesson_id):
    # A lesson URL sometimes addresses several different personal exercises.
    allowed = {f"/learn/tasks/{task_id}"}
    terms = [f'(tasks AND "{task_id}")']
    if lesson_id and course_id:
        siblings = archive.db.execute(
            """SELECT body,url FROM records WHERE source='lms' AND scope=?
               AND parent=? AND kind='material'""",
            ("course/" + course_id, "lesson/" + lesson_id),
        )
        exercises = [
            r
            for r in siblings
            if re.search(
                r"^(?:taskId: \d+|viewType: exercise\w+|type: (?:coding|quiz))$",
                r["body"],
                re.MULTILINE,
            )
        ]
        if len(exercises) == 1 and _value(exercises[0]["body"], "taskId") == task_id:
            path = urlsplit(exercises[0]["url"]).path.rstrip("/")
            allowed.update(
                {
                    path,
                    path.replace("/view/actual/", "/view/"),
                    f"/learn/longreads/{lesson_id}",
                }
            )
            terms.append(f'(longreads AND "{lesson_id}")')
    linked = []
    for row in archive.db.execute(
        """SELECT r.id,r.source,r.title,r.body FROM idx JOIN records r ON r.id=idx.rowid
           WHERE idx MATCH ? AND r.source IN ('time','mail','telegram')
           AND r.kind IN ('message','reply','email') ORDER BY r.published DESC,r.id""",
        (" OR ".join(terms),),
    ):
        text = re.split(r"\n(?:metadata|props):", row["body"], maxsplit=1)[0]
        for url in re.findall(r"https://[^\s<>\[\](){}/]+/[^\s<>\[\](){},]+", text):
            try:
                link = urlsplit(url.rstrip(".,;:!?"))
                matches = (
                    link.hostname in LMS_HOSTS and link.path.rstrip("/") in allowed
                )
            except ValueError:
                continue
            if matches:
                linked.append({key: row[key] for key in ("id", "source", "title")})
                break
    return linked


def assignment_location(row):
    """Course, lesson and exercise IDs from the personal task."""
    return tuple(
        _entity(row["body"], name) for name in ("course", "longread", "exercise")
    )


def assignment_material(archive, row):
    course, lesson, exercise = assignment_location(row)
    if course and lesson and exercise:
        return archive.db.execute(
            "SELECT * FROM records WHERE source='lms' AND scope=? AND key=? AND kind='material'",
            ("course/" + course, f"lesson/{lesson}/{exercise}"),
        ).fetchone()
    return None


def submission_evidence(archive, assignment_row):
    """Distinguish returned solutions, exercise resources and comment attachments."""
    row = assignment_row
    body = row["body"]
    task_id = row["scope"].removeprefix("task/")
    course_id, lesson_id = (_entity(body, key) for key in ("course", "longread"))
    material = assignment_material(archive, row)
    references = {}
    if material:
        scope, key = material["scope"], material["key"]
        for attachment in archive.db.execute(
            "SELECT id,key,title FROM records WHERE source='lms' AND scope=? AND parent=? AND kind='attachment' ORDER BY id",
            (scope, key),
        ):
            references[attachment["key"].rsplit("/", 1)[-1]] = _file(attachment)
    deadlines = []
    if row["due"]:
        deadlines.append(
            {"kind": "personal", "due": row["due"], "record_id": row["id"]}
        )
    if material:
        due = stamp(_value(material["body"], "deadline"))
        if due:
            deadlines.append(
                {"kind": "material", "due": due, "record_id": material["id"]}
            )

    attachments = {}
    comments = []
    for attachment in archive.db.execute(
        "SELECT id,key,title,parent FROM records WHERE source='lms' AND scope=? AND kind='attachment' ORDER BY id",
        (row["scope"],),
    ):
        if attachment["parent"] == "task":
            attachments[attachment["key"]] = attachment
        elif attachment["parent"].startswith("comment/"):
            comments.append(_file(attachment))

    task_detail = re.split(r"\n(?:listing|deadline): id: ", body, maxsplit=1)[0]
    exercise, _, solution = task_detail.partition("\nsolution: ")
    submitted_at = (
        stamp(_value(task_detail.partition("\nexercise:")[0], "submitAt")) or None
    )
    uploaded = []
    for text, is_solution in ((exercise, False), (solution, True)):
        for path in dict.fromkeys(re.findall(r"^filename: (.+)$", text, re.MULTILINE)):
            digest = hashlib.sha256(path.encode()).hexdigest()[:32]
            record = attachments.get("task/file/" + digest)
            if is_solution:
                uploaded.append(
                    _file(record)
                    if record
                    else {"title": path.rsplit("/", 1)[-1], "record_id": None}
                )
            elif record:
                references.setdefault(digest, _file(record))
    # A blank solution shell or an evaluated grade alone does not establish a submission.
    evidence = bool(
        submitted_at
        or uploaded
        or re.search(r"^(?:evaluatedAttemptId|solutionUrl): \S", solution, re.MULTILINE)
    )
    return {
        "submitted_at": submitted_at,
        "submission_status": "recorded" if evidence else "unconfirmed",
        "uploaded_files": uploaded,
        "reference_files": list(references.values()),
        "comment_files": comments,
        "linked_messages": _linked_messages(archive, task_id, course_id, lesson_id)
        if task_id.isdigit()
        else [],
        "deadlines": deadlines,
        "deadline_conflict": len({_instant(item["due"]) for item in deadlines}) > 1,
    }
