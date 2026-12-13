"""Account-wide CalDAV discovery and private ICS subscription support."""

import base64
import getpass
import hashlib
import mimetypes
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

import recurring_ical_events
from defusedxml import ElementTree as ET
from icalendar import Calendar

from ..auth import save
from ..common import YANDEX, Api, Problem, checked, render, same_origin, session, stamp
from ..extract import attachment
from ..file_io import max_bytes
from ..progress import track
from . import calendar_agenda as agenda
from . import calendar_checks as checks

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
ZONE = agenda.ZONE
FEED_HOSTS = {
    "calendar.yandex.ru",
    "calendar.yandex.com",
    "calendar.yandex.kz",
    "calendar.yandex.by",
}


def setup():
    print(
        "Press Enter for all calendars via CalDAV, or type ics for private Yandex export links."
    )
    if input("Method: ").strip().lower() == "ics":
        urls = []
        print(
            "Enter each private iCal export URL. Press Enter on an empty line to finish."
        )
        while url := getpass.getpass("Yandex iCal URL: ").strip():
            validate_feed(url)
            urls.append(url)
        if not urls:
            raise Problem("Add at least one calendar")
        data = {"feeds": urls}
    else:
        data = {
            "username": input("Yandex calendar account (full email): ").strip(),
            "password": getpass.getpass("Yandex Calendar app password: "),
        }
        if not all(data.values()):
            raise Problem("Both account and app password are required")
        api = dav_client(data)
        try:
            calendars(api, data["username"])
        finally:
            api.http.close()
    save("yandex", data)


def validate_feed(url):
    if not isinstance(url, str):
        raise Problem(checks.INCOMPLETE)
    u = urlsplit(url)
    if u.scheme != "https" or u.hostname not in FEED_HOSTS or u.username or u.password:
        raise Problem("Expected an HTTPS Yandex Calendar export link")


def dav_client(creds):
    api = Api(YANDEX)
    api.http.auth = (creds["username"], creds["password"])
    return api


def request_xml(api, method, path, depth, body):
    with api.request(
        method,
        path,
        headers={"Depth": str(depth), "Content-Type": "application/xml; charset=utf-8"},
        data=body.encode(),
    ) as r:
        tree = ET.fromstring(r.content)
    if tree.tag != "{DAV:}multistatus":
        raise Problem("Unexpected CalDAV response")
    return tree.findall("d:response", NS)


def props(response):
    for propstat in response.findall("d:propstat", NS):
        if " 200 " in (propstat.findtext("d:status", "", NS)):
            yield propstat.find("d:prop", NS)


def resources(responses):
    """A missing or repeated href would collapse separate records to one key."""
    seen = set()
    for response in responses:
        href = response.findtext("d:href", "", NS)
        if not href.strip():
            raise Problem(checks.INCOMPLETE)
        path = same_origin(YANDEX, href)
        if path in seen:
            raise Problem(checks.INCOMPLETE)
        seen.add(path)
        yield href, response


def propfind(api, path, depth, fields):
    body = f'<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>{fields}</d:prop></d:propfind>'
    return request_xml(api, "PROPFIND", path, depth, body)


def calendars(api, user):
    path = "/principals/users/" + quote(user, safe="@") + "/"
    homes = [
        href.text
        for r in propfind(api, path, 0, "<c:calendar-home-set/>")
        for p in props(r)
        for href in p.findall("c:calendar-home-set/d:href", NS)
        if href.text
    ]
    if not homes:
        raise Problem(
            "CalDAV did not return a calendar home. Check your Calendar app password"
        )
    result = {}
    for h in homes:
        listing = propfind(api, h, 1, "<d:resourcetype/><d:displayname/>")
        for href, response in resources(listing):
            fields = list(props(response))
            if not any(p.find("d:resourcetype", NS) is not None for p in fields):
                raise Problem(checks.INCOMPLETE)
            for p in fields:
                if p.find("d:resourcetype/c:calendar", NS) is not None:
                    result[href] = (
                        p.findtext("d:displayname", "", NS) or "Yandex Calendar"
                    )
    if not result:
        raise Problem("CalDAV returned no readable calendar collections")
    return result


def _today():
    return datetime.now(ZONE).date()


def event_date(component, field, *, floating=False):
    v = component.get(field)
    if v is None or not hasattr(v, "dt"):
        return None
    d = v.dt
    if not floating and isinstance(d, datetime) and not d.tzinfo:
        d = d.replace(tzinfo=ZONE)
    return d


def calendar_link(event):
    d = event_date(event, "DTSTART") or event_date(event, "DUE")
    if isinstance(d, datetime):
        d = d.astimezone(ZONE)
    return "https://calendar.yandex.ru/day" + ("?date=" + stamp(d)[:10] if d else "")


def parse(scan, scope, raw, name, resource=""):
    # A feed is a single unit. Use one day for both cache identity and
    # expansion, even if a large download finishes around midnight.
    day = _today()
    cursor_key = f"ics/{scope}/{resource}"
    digest = hashlib.sha256(raw.encode() if isinstance(raw, str) else raw)
    digest.update(("\0" + str(name)).encode())
    version = f"{agenda.FORMAT}/{day}/{digest.hexdigest()}"
    previous = scan.db.execute(
        "SELECT cursor FROM new_entry_cursors WHERE source=? AND scope=?",
        (scan.source, cursor_key),
    ).fetchone()
    if scan.new_only and previous and previous[0] == version:
        return
    if previous:
        # If B is interrupted after updating records, returning to A must
        # reapply A even when its original digest still matches the server.
        scan.db.execute(
            "DELETE FROM new_entry_cursors WHERE source=? AND scope=?",
            (scan.source, cursor_key),
        )
    issues = scan.problem_count
    _parse(scan, scope, raw, name, resource, day)
    if issues == scan.problem_count:
        if scan.new_only:
            scan.db.execute(
                "INSERT OR REPLACE INTO new_entry_cursors VALUES(?,?,?)",
                (scan.source, cursor_key, version),
            )
        else:
            scan.calendar_cursors.setdefault(scope, {})[cursor_key] = version


def _stored_components(scan, scope, resource):
    if not scan.new_only:
        return set()
    # Every old iCalendar component used to need two separate database reads.
    # Exclude incomplete files in the same scope so they still get a retry.
    return {
        row[0]
        for row in scan.db.execute(
            """SELECT key FROM records WHERE source='yandex' AND scope=? AND key GLOB ?
           AND kind IN ('calendar entry','calendar task')
           EXCEPT SELECT parent FROM records WHERE source='yandex' AND scope=?
           AND key GLOB ? AND kind='attachment' AND coverage IN ('unavailable','pending')""",
            (scope, resource + "/*", scope, resource + "/*"),
        )
    }


def _property(key, value):
    # to_ical drops the timezone parameter. A wall-time subtraction gives an
    # incorrect duration over a clock change, so preserve both UTC offsets.
    if key in ("DTSTART", "DTEND", "DUE") and value.params.get("TZID"):
        return stamp(value.dt)
    return (
        value.to_ical().decode(errors="replace") if hasattr(value, "to_ical") else value
    )


def _parse(scan, scope, raw, name, resource, day):
    try:
        cal = Calendar.from_ical(raw)
    except (ValueError, TypeError):
        raise Problem(checks.INVALID) from None
    before = scan.problem_count
    components = checks.components(cal)
    name = str(cal.get("X-WR-CALNAME") or name)

    def key(e):
        return "/".join(
            [
                resource,
                str(e.name),
                str(e["UID"]),
                stamp(event_date(e, "RECURRENCE-ID")),
            ]
        )

    def text(e):
        # Serialize unfolded properties, including locations, attendees, alarms, and recurrence rules.
        return "\n".join(
            f"{k}: {_property(k, v)}"
            for k, v in e.property_items()
            if k not in ("BEGIN", "END", "ATTACH")
        )

    repeating_tasks = {
        str(e["UID"]) for e in cal.walk("VTODO") if e.get("RRULE") or e.get("RDATE")
    }
    existing = _stored_components(scan, scope, resource)
    for e in components:
        if key(e) in existing:
            continue
        title = str(e.get("SUMMARY") or e.name)
        due = event_date(e, "DUE", floating=True)
        mode = (
            "calendar task"
            if e.name == "VTODO" and str(e["UID"]) not in repeating_tasks
            else "calendar entry"
        )
        scan.put(
            scope,
            key(e),
            mode,
            title,
            text(e),
            calendar_link(e),
            channel=name,
            published=event_date(e, "DTSTAMP"),
            due=due,
            state=str(e.get("STATUS", "")).lower(),
        )
        attachments = e.get("ATTACH", [])
        if not isinstance(attachments, list):
            attachments = [attachments]
        for i, file in enumerate(attachments):
            mime = str(file.params.get("FMTTYPE", ""))
            fname = str(
                file.params.get("FILENAME")
                or "attachment" + (mimetypes.guess_extension(mime) or "")
            )
            fk = key(e) + f"/attachment/{i}"
            if (
                str(file.params.get("ENCODING", "")).upper() == "BASE64"
                or str(file.params.get("VALUE", "")).upper() == "BINARY"
            ):
                payload = file.to_ical()
                if len(payload) > (max_bytes() + 2) * 4 // 3:
                    scan.put(
                        scope,
                        fk,
                        "attachment",
                        fname,
                        "File exceeds CU_FILE_MIB",
                        calendar_link(e),
                        parent=key(e),
                        coverage="unparsed",
                    )
                    continue
                attachment(
                    scan,
                    scope,
                    fk,
                    hashlib.sha256(payload).hexdigest(),
                    fname,
                    calendar_link(e),
                    lambda data=payload: base64.b64decode(data),
                    channel=name,
                    parent=key(e),
                    mime=mime,
                )
            else:
                scan.put(
                    scope,
                    fk,
                    "attachment",
                    fname,
                    "Calendar references an external attachment. " + str(file),
                    calendar_link(e),
                    channel=name,
                    parent=key(e),
                    coverage="unparsed",
                )
    today = datetime.combine(day, datetime.min.time(), ZONE)
    first, until = today - timedelta(days=1), today + timedelta(days=91)

    def occurrence(event, field, kind, fallback):
        # Keep the original key convention for existing citations. Floating
        # date-times themselves must follow the selected display timezone.
        due = event_date(event, field)
        return agenda.Occurrence(
            "occurrence/" + key(event) + "/" + stamp(due),
            kind,
            str(event.get("SUMMARY") or fallback),
            text(event),
            calendar_link(event),
            stamp(event_date(event, field, floating=True)),
            str(event.get("STATUS", "")).lower(),
        )

    dates = [
        occurrence(e, "DTSTART", "event", "Event")
        for e in recurring_ical_events.of(cal).between(first, until)
    ]
    if repeating_tasks:
        for e in recurring_ical_events.of(cal, components=("VTODO",)).between(
            first, until
        ):
            if str(e["UID"]) in repeating_tasks:
                field = "DUE" if "DUE" in e else "DTSTART"
                dates.append(occurrence(e, field, "calendar task", "Task"))
    agenda.publish(
        scan,
        scope,
        name,
        dates,
        first.date(),
        until.date(),
        resource=resource,
        complete=before == scan.problem_count,
    )


def _web_layers(scan, api, config, docs):
    from ..yandex_web import model

    snapshot = next(
        (doc["get-user-layers"] for doc in docs if "get-user-layers" in doc), None
    )
    if snapshot is not None:
        try:
            layers = checks.layers(snapshot)
        except Problem:
            pass
        else:
            # A bootstrap payload may be abbreviated. Confirm missing layers
            # through the account model before removing their saved events.
            scopes = {"layer/" + str(row["id"]) for row in layers}
            if scan.new_only or all(
                row[0] in scopes
                for row in scan.db.execute(
                    "SELECT DISTINCT scope FROM records WHERE source='yandex' AND scope LIKE 'layer/%'"
                )
            ):
                return layers
    return checks.layers(model(api, config, "get-user-layers", {}))


def _shared_calendar(scan, api, config, scope, layer):
    from ..yandex_web import model

    day = datetime.now(ZONE).date()
    first, end = day - timedelta(days=365), day + timedelta(days=365)
    start = first
    dates = []
    while start < end:
        until = min(end, start + timedelta(days=28))
        result = model(
            api,
            config,
            "get-events",
            {
                "layerId": layer["id"],
                "showDeclined": True,
                "limitAttendees": False,
                "from": str(start),
                "to": str(until),
            },
        )
        for event in checks.shared_events(result):
            identifier = str(event["id"])
            key = identifier + "/" + str(event["start"])
            dates.append(
                agenda.Occurrence(
                    key,
                    "event",
                    str(event.get("name") or "Event"),
                    render(event),
                    "https://calendar.yandex.ru/event/" + identifier,
                    stamp(event["start"]),
                    str(event.get("status", "")).lower(),
                )
            )
        start = until
    agenda.publish(
        scan,
        scope,
        layer["name"],
        dates,
        day - timedelta(days=1) if scan.new_only else first,
        end,
    )
    if not scan.new_only:
        # Discovery is bounded. Only reconcile events whose start was
        # actually in the requested date range in Moscow.
        scan.db.execute(
            """UPDATE records SET seen=? WHERE source='yandex' AND scope=? AND seen!=?
               AND (kind!='event' OR coalesce(date(due,'+3 hours') NOT BETWEEN ? AND ?,1))""",
            (scan.tag, scope, scan.tag, str(first), str(end - timedelta(days=1))),
        )
        scan.complete(scope)
    scan.issue(
        scope,
        "Shared Calendar date-range view covers the previous and next 365 days. Connect via CalDAV for the full collection",
    )


def sync_web(scan, creds):
    from ..yandex_web import BASE, bootstrap, model

    api = Api(BASE["yandex"], creds)
    try:
        config, docs = bootstrap(api)
        layers = _web_layers(scan, api, config, docs)
        scopes = set()
        for layer in track("calendars", layers):
            scope = "layer/" + str(layer["id"])
            scopes.add(scope)
            with scan.guard(scope):
                previous = scan.problem_count
                if layer.get("isOwner"):
                    # This is the private iCal download available on the calendar's Export tab.
                    token = model(
                        api,
                        config,
                        "do-obtain-layer-private-token",
                        {"id": layer["id"]},
                    ).get("token")
                    if not isinstance(token, str) or not token.strip():
                        raise Problem(checks.INCOMPLETE)
                    with api.request(
                        "GET",
                        "/export/ics.xml",
                        params={"private_token": token, "tz_id": "Europe/Moscow"},
                    ) as r:
                        parse(scan, scope, r.content, layer["name"])
                    if previous == scan.problem_count:
                        scan.complete(scope)
                else:
                    _shared_calendar(scan, api, config, scope, layer)
        if not scan.problem_count and not getattr(scan, "new_only", False):
            for (scope,) in list(
                scan.db.execute(
                    "SELECT DISTINCT scope FROM records WHERE source='yandex'"
                )
            ):
                if scope not in scopes:
                    scan.complete(scope)
    finally:
        api.http.close()


def sync(scan, creds, full=False):
    if "cookie" in creds:
        return sync_web(scan, creds)
    scopes = set()
    if "feeds" in creds:
        feeds = creds["feeds"]
        if not isinstance(feeds, list) or not feeds:
            raise Problem(checks.INCOMPLETE)
        for url in feeds:
            validate_feed(url)
        if len(set(feeds)) != len(feeds):
            raise Problem(checks.INCOMPLETE)
        for i, url in enumerate(track("calendars", feeds), 1):
            # The URL may contain a private subscription token. Store only an opaque identifier.
            scope = "feed/" + hashlib.sha256(url.encode()).hexdigest()[:20]
            scopes.add(scope)
            with scan.guard(scope):
                previous = scan.problem_count
                with (
                    session() as http,
                    checked(
                        http.get(url, timeout=(12, 90), allow_redirects=False)
                    ) as r,
                ):
                    parse(scan, scope, r.content, f"Yandex calendar {i}")
                if previous == scan.problem_count:
                    scan.complete(scope)
    else:
        api = dav_client(creds)
        try:
            for href, name in track(
                "calendars", calendars(api, creds["username"]).items()
            ):
                scope = "calendar/" + hashlib.sha256(href.encode()).hexdigest()[:20]
                scopes.add(scope)
                with scan.guard(scope):
                    report = '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR"/></c:filter></c:calendar-query>'
                    previous = scan.problem_count
                    listing = request_xml(api, "REPORT", href, 1, report)
                    current = set()
                    for path, r in resources(listing):
                        resource = hashlib.sha256(path.encode()).hexdigest()[:20]
                        current.add(resource)
                        with scan.guard(scope + "/" + resource):
                            content = next(
                                (
                                    p.findtext("c:calendar-data", None, NS)
                                    for p in props(r)
                                    if p.find("c:calendar-data", NS) is not None
                                ),
                                None,
                            )
                            if not content:
                                raise Problem(
                                    "CalDAV resource contained no calendar data"
                                )
                            parse(scan, scope, content, name, resource)
                    if previous == scan.problem_count:
                        if scan.new_only:
                            day = datetime.now(ZONE).date()
                            agenda.missing_resources(
                                scan,
                                scope,
                                current,
                                day - timedelta(days=1),
                                day + timedelta(days=91),
                            )
                        scan.complete(scope)
        finally:
            api.http.close()
    if not scan.problem_count and not getattr(scan, "new_only", False):
        for (old,) in list(
            scan.db.execute("SELECT DISTINCT scope FROM records WHERE source='yandex'")
        ):
            if old not in scopes:
                scan.complete(old)
