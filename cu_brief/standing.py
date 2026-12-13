"""Read personal LMS results, activity settings and the linked course syllabus."""

import json
import math
import re
from collections import defaultdict
from datetime import UTC, datetime
from urllib.parse import urlsplit


def _fields(text):
    return dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)


def _groups(text, start):
    """Split the LMS text renderer's repeated top-level objects."""
    blocks = re.split(r"(?m)^(?=" + re.escape(start) + r": )", text)
    return [_fields(block) for block in blocks if block.startswith(start + ": ")]


def _number(value):
    if value is None or not re.fullmatch(r"-?\d+(?:[.,]\d+)?", str(value)):
        return None
    number = float(str(value).replace(",", "."))
    return number if math.isfinite(number) else None


def _integer(value):
    if value is None or not re.fullmatch(r"[0-9]{1,19}", str(value)):
        return None
    number = int(value)
    return number if number < 2**63 else None


def _flag(value):
    return {"True": True, "False": False}.get(value)


def _summary(fields):
    return {
        "total": _number(fields.get("total")),
        "activities_blocked": _flag(fields.get("activitiesBlockerTriggered")),
        "course_blocked": _flag(fields.get("courseBlockerTriggered")),
        "blocker_enabled": _flag(fields.get("blockerEnabled")),
        "blocker_score": _number(fields.get("blockerScore")),
    }


def _checked(row):
    # A general LMS sync may have skipped this exact resource. Only a
    # successful fetch of the results themselves can supply its time.
    if not row or not row["version"].startswith("scores:"):
        return None
    try:
        date = datetime.fromisoformat(row["version"][7:])
        if date.tzinfo:
            return date.astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        pass
    return None


def _overview(db):
    row = db.execute(
        """SELECT id,body,version FROM records WHERE source='lms'
           AND scope IN ('/performance/student','student') AND key='/performance/student'
           ORDER BY scope='/performance/student' DESC LIMIT 1"""
    ).fetchone()
    if not row:
        # Older archives sometimes used another scope for the student endpoint.
        row = db.execute(
            """SELECT id,body,version FROM records WHERE source='lms'
               AND key='/performance/student' ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    fields = {}
    if row:
        fields = {
            _integer(item["id"]): item
            for item in _groups(row["body"].removeprefix("courses: "), "id")
        }
    return row, fields


def _snapshots(db, identifier=None):
    """Use one indexed lookup per record group, independent of course count."""
    query = (
        "SELECT id,scope,title,body FROM records WHERE source='lms' AND kind='course'"
    )
    if identifier is not None:
        query += " AND scope=?"
    records = {
        row["scope"]: {"course": row}
        for row in db.execute(
            query + " ORDER BY title,id",
            (f"course/{identifier}",) if identifier is not None else (),
        )
        if row["scope"].startswith("course/") and _integer(row["scope"][7:])
    }
    if not records:
        return
    for row in db.execute(
        """SELECT r.id,r.scope,r.key,r.body,r.version FROM json_each(?) ids
           CROSS JOIN records r ON r.source='lms' AND r.scope=ids.value
             AND r.key IN ('details','details/activities','details/student-performance')""",
        (json.dumps(list(records)),),
    ):
        records[row["scope"]][row["key"]] = row
    overview, results = _overview(db)
    gaps = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lms_score_gaps'"
    ).fetchone():
        gaps = dict(db.execute("SELECT scope,reason FROM lms_score_gaps"))
    for scope, rows in records.items():
        course_id = int(scope[7:])
        row = rows["course"]
        fields = results.get(course_id, {})
        settings = rows.get("details/activities")
        performance = rows.get("details/student-performance")
        official, summary = _official_blockers(performance)
        sources = {"course": row["id"]}
        if overview and fields:
            sources["overview"] = overview["id"]
        if performance:
            sources["performance"] = performance["id"]
        if settings:
            sources["activities"] = settings["id"]

        # Overview and course responses may disagree. Prefer the course's
        # own personal results and attribute every fallback separately.
        result = _summary(fields)
        source_rows = {k: overview for k, v in result.items() if v is not None}
        for key, value in summary.items():
            if value is not None:
                result[key] = value
                source_rows[key] = performance
        checks = [_checked(r) for r in source_rows.values()]
        detail = {
            "id": course_id,
            "title": row["title"],
            "record_id": row["id"],
            **result,
            "enrollment": fields.get("courseStudentsStatus"),
            "checked_at": min(checks) if checks and all(checks) else None,
            "check_issue": gaps.get(scope),
            "summary_sources": {key: r["id"] for key, r in source_rows.items()},
            "sources": sources,
            "official_blockers": official,
        }
        yield detail, rows


def courses(archive):
    """Enrolled and listener courses. Totals use the same authority as course()."""
    return {"courses": [item for item, _ in _snapshots(archive.db)]}


def _tasks(performance):
    if not performance:
        return {}
    tasks = performance["body"].partition("\nblockers:")[0].removeprefix("tasks: ")
    return {tid: task for task in _groups(tasks, "id") if (tid := _integer(task["id"]))}


def _personal_assessments(tasks, assignments, source_id):
    by_activity = defaultdict(dict)
    for task_id, task in tasks.items():
        activity = task.get("activity", "").removeprefix("id: ")
        row = assignments.get(f"task/{task_id}")
        by_activity[activity][task_id] = {
            "task_id": task_id,
            "exercise_id": _integer(task.get("exerciseId")),
            "title": row["title"] if row else f"Задание LMS №{task_id}",
            "state": task.get("state"),
            "score": _number(task.get("score")),
            "max_score": _number(task.get("maxScore")),
            "normalized_score": _number(task.get("normalizedScore")),
            "record_id": row["id"] if row else None,
            "source_id": row["id"] if row else source_id,
        }
    return by_activity


def _activities(settings, performance, personal):
    result = []
    for fields in _groups(settings, "exercisesCount"):
        activity = fields.get("id")
        if not activity:
            continue
        assessments = list(personal[activity].values())
        scores = [
            item["normalized_score"]
            for item in assessments
            if item["state"] in {"evaluated", "failed"}
        ]
        values = [value for value in scores if value is not None]
        average = sum(values) / len(values) if values else None
        requirements = []
        count = _integer(fields.get("atLeastScoreBlocker", "").removeprefix("count: "))
        threshold = _number(fields.get("threshold"))
        incomplete = not performance.startswith("tasks: ") or None in scores
        if count is not None and threshold is not None:
            achieved = sum(value >= threshold for value in values)
            status = (
                "met"
                if achieved >= count
                else "unknown"
                if incomplete or not values
                else "unmet"
            )
            requirements.append(
                {
                    "kind": "count",
                    "threshold": threshold,
                    "needed": count,
                    "achieved": None if incomplete and not values else achieved,
                    "status": status,
                }
            )
        threshold = _number(fields.get("averageScoreThreshold"))
        expected = _integer(fields.get("maxExercisesCount"))
        if threshold is not None:
            status = "unknown"
            if average is not None and expected == len(values) and not incomplete:
                status = "met" if average >= threshold else "unmet"
            requirements.append(
                {
                    "kind": "average",
                    "threshold": threshold,
                    "needed": None,
                    "achieved": average,
                    "status": status,
                }
            )
        result.append(
            {
                "id": _integer(activity),
                "name": fields.get("name", ""),
                "weight": _number(fields.get("weight")),
                "weight_scope": "activity",
                "assessments": assessments,
                "expected": expected,
                "best_count": _integer(fields.get("bestScoresCount")),
                "graded": len(values) if performance.startswith("tasks: ") else None,
                "average": average,
                "requirements": requirements,
            }
        )
    return result


def _syllabus_path(record):
    url = _fields(record["body"]).get("syllabusUrl", "")
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    if re.fullmatch(r"/space/[\w-]+/article/[\w-]+", path):
        return path
    return None


def _official_blockers(performance):
    if performance is None:
        return None, {}
    marker = re.search(r"^blockers:[ \t]*", performance["body"], re.MULTILINE)
    if not marker:
        return None, {}
    text = performance["body"][marker.end() :]
    blockers = []
    for fields in _groups(text, "activityId"):
        blockers.append(
            {
                "activity_id": _integer(fields["activityId"]),
                "name": fields.get("activityName"),
                "needed": _integer(
                    fields.get("atLeastScoreBlocker", "").removeprefix("count: ")
                ),
                "threshold": _number(fields.get("threshold")),
                "average_threshold": _number(fields.get("averageScoreThreshold")),
                "record_id": performance["id"],
            }
        )
    return blockers, _summary(_fields(text))


def _recovery(syllabus):
    guidance = []
    if syllabus:
        for line in syllabus["body"].splitlines():
            if line.startswith(("Пересдача —", "Retake is ", "Retake\xa0is ")):
                guidance.append(
                    {
                        "text": line.split("Подробнее")[0]
                        .split("More details")[0]
                        .strip(),
                        "record_id": syllabus["id"],
                    }
                )
    return guidance


def _next_steps(activities, blockers):
    steps = []
    by_id = {a["id"]: a for a in activities}
    for blocker in blockers or []:
        activity = by_id.get(blocker["activity_id"], {})
        threshold = blocker["threshold"]
        below = [
            x
            for x in activity.get("assessments", [])
            if x["normalized_score"] is not None
            and threshold is not None
            and x["normalized_score"] < threshold
        ]
        records = [blocker["record_id"], *(x["source_id"] for x in below)]
        text = f"Уточни у команды курса, какие работы по активности «{blocker['name']}» ещё можно закрыть и в какие сроки."
        steps.append(
            {
                "activity_id": blocker["activity_id"],
                "text": text,
                "record_ids": list(dict.fromkeys(records)),
                "personal_eligibility": None,
                "personal_retake_date": None,
            }
        )
    return steps


def _results(archive, identifier=None):
    db = archive.db
    snapshots = list(_snapshots(db, identifier))
    if not snapshots:
        return
    tasks = {
        item["id"]: _tasks(rows.get("details/student-performance"))
        for item, rows in snapshots
    }
    paths = {
        item["id"]: _syllabus_path(rows.get("details") or rows["course"])
        for item, rows in snapshots
    }
    assignments = {
        row["scope"]: row
        for row in db.execute(
            """SELECT r.id,r.scope,r.title FROM json_each(?) ids
              CROSS JOIN records r ON r.source='lms' AND r.scope=ids.value
                AND r.key='task' AND r.kind='assignment'""",
            (json.dumps([f"task/{tid}" for group in tasks.values() for tid in group]),),
        )
    }
    syllabi = {
        row["key"]: row
        for row in db.execute(
            """SELECT id,key,body FROM records WHERE source='handlog'
            AND kind IN ('handbook article','article') AND key IN (SELECT value FROM json_each(?))
            AND coverage!='unavailable'""",
            (json.dumps([p for p in paths.values() if p]),),
        )
    }
    for detail, rows in snapshots:
        syllabus = syllabi.get(paths[detail["id"]])
        if syllabus:
            detail["sources"]["syllabus"] = syllabus["id"]
        performance = rows.get("details/student-performance")
        settings = rows.get("details/activities")
        personal = _personal_assessments(
            tasks[detail["id"]], assignments, detail["sources"].get("performance")
        )
        activities = _activities(
            settings["body"] if settings else "",
            performance["body"] if performance else "",
            personal,
        )
        configured = {str(item["id"]) for item in activities}
        other = [
            t
            for key, group in personal.items()
            if key not in configured
            for t in group.values()
        ]
        rules, threshold = _rules(syllabus)
        yield (
            {
                **detail,
                "activities": activities,
                "other_assessments": other,
                "syllabus_path": syllabus["key"] if syllabus else None,
                "pass_threshold": threshold,
            },
            syllabus,
            rules,
            performance,
        )


def _rules(syllabus):
    rules = []
    threshold = None
    if syllabus:
        section = re.search(
            r"^(?:Система оценивания и блокеры|Блокеры|Completion Requirements)[ \t]*\n"
            r"(.*?)(?=^(?:Формат пересдач|Retake and Resubmission|Resubmission Policy)|\Z)",
            syllabus["body"],
            re.DOTALL | re.MULTILINE | re.IGNORECASE,
        )
        if section:
            rules = [line.strip() for line in section[1].splitlines() if line.strip()]
            match = re.search(
                r"(?:Чтобы сдать курс, (?:тебе )?нужно набрать не менее |"
                r"To pass the course, you must achieve a (?:minimum score of |total score of at least ))"
                r"(\d+(?:[.,]\d+)?)",
                " ".join(rules),
                re.IGNORECASE,
            )
            if match and "Блокеры" not in rules:
                threshold = _number(match[1])
    return rules, threshold


def scorebook(archive, identifier=None):
    """Local academic results, without chat excerpts or full handbook bodies."""
    return {"courses": [detail for detail, *_ in _results(archive, identifier)]}


def course(archive, identifier):
    """Detail one course. An absent score, rule or threshold stays unknown."""
    identifier = _integer(str(identifier).removeprefix("course/"))
    if not identifier:
        return None
    result = next(_results(archive, identifier), None)
    if result is None:
        return None
    detail, syllabus, rules, performance = result
    performance_text = performance["body"] if performance else ""
    activities = detail["activities"]
    official_blockers = detail["official_blockers"]
    threshold = detail["pass_threshold"]
    gaps = []
    if not activities:
        gaps.append("В архиве нет настроек активностей LMS.")
    if not performance_text.startswith("tasks: "):
        gaps.append("В архиве нет списка личных результатов LMS.")
    if threshold is None:
        gaps.append("Проходной балл по формуле курса не подтверждён.")
    recovery = _recovery(syllabus)
    return {
        **detail,
        "recovery_guidance": recovery,
        "next_steps": _next_steps(activities, official_blockers),
        "syllabus_rules": rules,
        "gaps": gaps,
    }
