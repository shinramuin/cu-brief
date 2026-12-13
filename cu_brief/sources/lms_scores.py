"""Refresh course totals and personal activity breakdowns without a course import."""

import math
import re

from ..common import Problem, SessionExpired, now, render
from ..progress import track
from ..read_ahead import read_ahead

OVERVIEW = "/performance/student"
PERFORMANCE = "/student-performance"
ACTIVITIES = "/activities"


def _id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)) or int(value) >= 2**63:
        raise Problem("Unexpected LMS result identifier")
    return int(value)


def _rows(values, first):
    """Use the same leading field for every object in the archive's flat text."""
    if not isinstance(values, list):
        raise Problem("Missing LMS result list")
    result = []
    seen = set()
    for row in values:
        if not isinstance(row, dict) or first not in row:
            raise Problem("Incomplete LMS result")
        key = _id(row.get("activityId" if first == "activityId" else "id"))
        if key in seen:
            raise Problem("Repeated LMS result")
        seen.add(key)
        result.append({first: row[first], **row})
    return result


def _numbers(row, *fields):
    for field in fields:
        value = row.get(field)
        if value is not None and (
            not re.fullmatch(r"-?[0-9]+(?:[.,][0-9]+)?", str(value))
            or not math.isfinite(float(str(value).replace(",", ".")))
        ):
            raise Problem("Unexpected LMS result number")


def _summary(row):
    _numbers(row, "total", "blockerScore")
    for key in (
        "courseBlockerTriggered",
        "activitiesBlockerTriggered",
        "blockerEnabled",
    ):
        if row.get(key) is not None and not isinstance(row[key], bool):
            raise Problem("Unexpected LMS blocker flag")


def _overview(data):
    if not isinstance(data, dict):
        raise Problem("Unexpected LMS result summary")
    rows = _rows(data.get("courses"), "id")
    if not rows:
        raise Problem("Empty LMS result summary")
    for row in rows:
        _summary(row)
    return {"courses": rows, **{k: v for k, v in data.items() if k != "courses"}}


def _prepare(db, scope, endpoint, data):
    if endpoint == OVERVIEW:
        return _overview(data)
    if endpoint == ACTIVITIES:
        result = _rows(data, "exercisesCount")
        for activity in result:
            _numbers(
                activity,
                "weight",
                "averageScoreThreshold",
                "maxExercisesCount",
                "exercisesCount",
            )
        empty = not result
    else:
        if not isinstance(data, dict) or "total" not in data:
            raise Problem("Unexpected LMS course results")
        if "courseId" in data and scope != f"course/{_id(data['courseId'])}":
            raise Problem("Results belong to a different course")
        _summary(data)
        tasks = _rows(data.get("tasks"), "id")
        for item in tasks:
            if not isinstance(item.get("state"), str) or not item["state"]:
                raise Problem("Missing LMS result state")
            _numbers(item, "score", "maxScore", "normalizedScore")
            if isinstance(item.get("activity"), dict):
                activity = item["activity"]
                item["activity"] = {"id": _id(activity.get("id")), **activity}
        blockers = _rows(data.get("blockers"), "activityId")
        for item in blockers:
            _numbers(item, "averageScoreThreshold", "threshold")
        result = {
            "tasks": tasks,
            "blockers": blockers,
            **{k: v for k, v in data.items() if k not in ("tasks", "blockers")},
        }
        empty = not tasks
    if empty:
        old = db.execute(
            """SELECT 1 FROM records WHERE source='lms' AND scope=? AND key=?
                          AND (body LIKE 'tasks: id:%' OR body LIKE 'exercisesCount:%')""",
            (scope, "details" + endpoint),
        ).fetchone()
        if old:
            raise Problem("LMS response would erase previous results")
    return result


def prepare(db, scope, endpoint, data, *, strict=False):
    """Timestamp an actual, validated response. Append-only skips never call this."""
    if endpoint not in (OVERVIEW, PERFORMANCE, ACTIVITIES):
        return render(data), ""
    if not strict and data == {}:
        # Some courses have no grade data at enrollment. Never overwrite an
        # existing result with the placeholder or date it as a new score.
        key = endpoint if endpoint == OVERVIEW else "details" + endpoint
        if not db.execute(
            "SELECT 1 FROM records WHERE source='lms' AND scope=? AND key=? AND body!=''",
            (scope, key),
        ).fetchone():
            return "", ""
    return render(_prepare(db, scope, endpoint, data)), "scores:" + now()


def _pair(api, start, root, cid):
    path = f"{root}/courses/{cid}"
    if start is None:
        return api.json(path + PERFORMANCE), api.json(path + ACTIVITIES)
    pending = start(path + ACTIVITIES)
    try:
        performance = api.json(path + PERFORMANCE)
    except Problem as exc:
        if not isinstance(exc, SessionExpired):
            # A confirmed expiry on either connection stops the entire check.
            pending.result()
        raise
    return performance, pending.result()


def load_course(
    scan,
    api,
    start,
    root,
    cid,
    name,
    endpoints=(PERFORMANCE, ACTIVITIES),
    *,
    strict=True,
):
    """Fetch before acquiring the write lock. The worker never touches SQLite."""
    scope = f"course/{cid}"
    if len(endpoints) == 2:
        data = _pair(api, start, root, cid)
    else:
        data = (api.json(f"{root}/courses/{cid}" + endpoints[0]),)
    rows = [
        (endpoint, *prepare(scan.db, scope, endpoint, payload, strict=strict))
        for endpoint, payload in zip(endpoints, data, strict=True)
    ]
    return scope, name, f"{api.base}/learn/courses/view/actual/{cid}", rows


def store_course(scan, update):
    scope, name, url, rows = update
    for endpoint, body, version in rows:
        scan.put(
            scope,
            "details" + endpoint,
            "course information",
            name + " " + endpoint[1:],
            body,
            url,
            channel=name,
            version=version,
        )
    if any(path == PERFORMANCE and version for path, _, version in rows):
        scan.db.execute("DELETE FROM lms_score_gaps WHERE scope=?", (scope,))


def check(scan, creds):
    """Publish validated response pairs together, without reconciling LMS history."""
    from . import lms

    local = {
        int(row["scope"][7:]): row["title"]
        for row in scan.db.execute(
            "SELECT scope,title FROM records WHERE source='lms' AND kind='course'"
        )
        if re.fullmatch(r"course/[1-9][0-9]{0,18}", row["scope"])
    }
    if not local:
        raise Problem("No saved LMS courses. Run an LMS import first")
    updates = []
    api = lms._client(creds)
    try:
        summary = _overview(api.json(lms.ROOT + OVERVIEW))
        enrolled = {_id(row["id"]) for row in summary["courses"]}
        gaps = {f"course/{cid}": "not_listed" for cid in local.keys() - enrolled}
        targets = sorted(local.keys() & enrolled)
        with read_ahead(lambda: lms._client(creds)) as start:
            for cid in track("courses", targets):
                try:
                    rows = load_course(scan, api, start, lms.ROOT, cid, local[cid])
                except SessionExpired:
                    raise
                except Problem:
                    gaps[f"course/{cid}"] = "unavailable"
                    continue
                updates.append(rows)
    finally:
        api.http.close()
    if not updates:
        raise Problem("No confirmed course results. Check the LMS import")
    # Keep a mixed or incomplete response out of the global fallback record.
    complete = len(updates) == len(local) == len(enrolled)
    with scan.db:
        scan.db.execute("BEGIN IMMEDIATE")
        for rows in updates:
            store_course(scan, rows)
        scan.db.executemany(
            "INSERT OR REPLACE INTO lms_score_gaps VALUES (?,?)", gaps.items()
        )
        if complete:
            scan.put(
                OVERVIEW,
                OVERVIEW,
                "student information",
                "student",
                render(summary),
                api.base + "/learn",
                channel="LMS",
                version="scores:" + now(),
            )
    return len(updates), complete
