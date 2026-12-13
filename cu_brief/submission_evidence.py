"""Find archived evidence attached to a specific personal LMS assignment."""

import hashlib
import re
from datetime import datetime
from urllib.parse import urlsplit

from .archive import VISIBLE_RECORD
from .attachments import archived_files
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
        f"""SELECT r.id,r.source,r.title,r.body FROM idx JOIN records r ON r.id=idx.rowid
           WHERE idx MATCH ? AND {VISIBLE_RECORD} AND r.source IN ('time','mail','telegram')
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


def task_parts(body):
    """The listing and deadline snapshots can repeat exercise fields."""
    detail = re.split(r"\n(?:listing|deadline): id: ", body, maxsplit=1)[0]
    exercise, _, solution = detail.partition("\nsolution:")
    return exercise, solution.lstrip()


def _paths(text):
    return {
        hashlib.sha256(path.encode()).hexdigest()[:32]: path.rsplit("/", 1)[-1]
        for path in re.findall(
            r"^(?:attachments: )?filename: (.+)$", text, re.MULTILINE
        )
    }


def _deadlines(row, material):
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
    return deadlines


def assignment_assets(archive, row, material):
    """Resolve the same file identities for native details and study tools.

    A digest identifies an LMS path, not a display filename. Match submitted
    work only to task attachments explicitly mentioned in the solution.
    """
    task = (row["scope"], row["key"])
    parents = [task]
    if material:
        # A later task alias of the same handout must not invalidate existing
        # checklist keys. Prefer the exercise when both texts are equally good.
        parents.insert(0, (material["scope"], material["key"]))
    shared = set(parents)
    parents.extend(
        (row["scope"], r[0])
        for r in archive.db.execute(
            """SELECT DISTINCT parent FROM records INDEXED BY by_scope
               WHERE source='lms' AND scope=? AND parent GLOB 'comment/*'
               AND kind IN ('attachment','linked attachment') ORDER BY parent""",
            (row["scope"],),
        )
    )
    exercise, solution = task_parts(row["body"])
    references, uploads = _paths(exercise), _paths(solution)
    missing = dict(uploads)

    def role_of(file):
        if file["parent"].startswith("comment/"):
            return "comment"
        if (file["scope"], file["parent"]) != task:
            return "reference"
        prefix = row["key"] + "/file/"
        if file["key"].startswith(prefix):
            digest = file["key"][len(prefix) :]
            if digest in uploads:
                missing.pop(digest, None)
                return "submission"
            if digest in references:
                return "reference"
        return "other"

    files = archived_files(archive, "lms", parents, shared, role_of=role_of)

    def by_role(role):
        return [
            {
                "record_id": f["id"],
                "title": f["title"],
                "coverage": f["coverage"],
                "saved": f["saved"],
            }
            for f in files
            if f["role"] == role
        ]

    submitted_at = _value(exercise.partition("\nexercise:")[0], "submitAt")
    if not (
        submitted_at
        and len(submitted_at) > 10
        and isinstance(_instant(submitted_at), datetime)
    ):
        submitted_at = None
    # A blank solution shell or an evaluated grade alone does not establish a submission.
    recorded = bool(
        submitted_at
        or uploads
        or re.search(
            r"^evaluatedAttemptId: [1-9]\d*$|^solutionUrl: https?://\S+",
            solution,
            re.MULTILINE,
        )
    )
    deadlines = _deadlines(row, material)
    return files, {
        "submitted_at": submitted_at,
        "submission_status": "recorded" if recorded else "unconfirmed",
        "uploaded_files": by_role("submission")
        + [
            {
                "title": name,
                "record_id": None,
                "coverage": "unavailable",
                "saved": False,
            }
            for name in missing.values()
        ],
        "reference_files": by_role("reference"),
        "comment_files": by_role("comment"),
        "other_files": by_role("other"),
        "deadlines": deadlines,
        "deadline_conflict": len({_instant(item["due"]) for item in deadlines}) > 1,
    }


def submission_evidence(archive, assignment_row):
    row = assignment_row
    _, official = assignment_assets(archive, row, assignment_material(archive, row))
    course_id, lesson_id, _ = assignment_location(row)
    task_id = row["scope"].removeprefix("task/")
    official["linked_messages"] = (
        _linked_messages(archive, task_id, course_id, lesson_id)
        if task_id.isdigit()
        else []
    )
    return official
