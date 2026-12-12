"""Account-wide CalDAV discovery and private ICS subscription support."""

import base64
import getpass
import hashlib
import mimetypes
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import recurring_ical_events
from defusedxml import ElementTree as ET
from icalendar import Calendar

from ..auth import save
from ..common import YANDEX, Api, Problem, checked, same_origin, session, stamp
from ..extract import attachment
from ..file_io import max_bytes
from ..sync_modes import known, pending_downloads

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
ZONE = ZoneInfo("Europe/Moscow")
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
        for response in propfind(api, h, 1, "<d:resourcetype/><d:displayname/>"):
            for p in props(response):
                if p.find("d:resourcetype/c:calendar", NS) is not None:
                    href = response.findtext("d:href", "", NS)
                    same_origin(YANDEX, href)
                    result[href] = (
                        p.findtext("d:displayname", "", NS) or "Yandex Calendar"
                    )
    if not result:
        raise Problem("CalDAV returned no readable calendar collections")
    return result


def event_date(component, field):
    v = component.get(field)
    if v is None or not hasattr(v, "dt"):
        return None
    d = v.dt
    if isinstance(d, datetime) and not d.tzinfo:
        d = d.replace(tzinfo=ZONE)
    return d


def calendar_link(event):
    d = event_date(event, "DTSTART") or event_date(event, "DUE")
    return "https://calendar.yandex.ru/day" + ("?date=" + stamp(d)[:10] if d else "")


def parse(scan, scope, raw, name, resource=""):
    if getattr(scan, "new_only", False):
        # A feed can be fetched as a single unit. Include the day because the
        # recurrence window moves even when the server returns identical bytes.
        cursor_key = f"ics/{scope}/{resource}"
        digest = hashlib.sha256(
            raw.encode() if isinstance(raw, str) else raw
        ).hexdigest()
        version = f"{datetime.now(ZONE).date()}/{digest}"
        previous = scan.db.execute(
            "SELECT cursor FROM new_entry_cursors WHERE source=? AND scope=?",
            (scan.source, cursor_key),
        ).fetchone()
        if previous and previous[0] == version:
            return
        issues = scan.problem_count
        _parse(scan, scope, raw, name, resource)
        if issues == scan.problem_count:
            scan.db.execute(
                "INSERT OR REPLACE INTO new_entry_cursors VALUES(?,?,?)",
                (scan.source, cursor_key, version),
            )
        return
    _parse(scan, scope, raw, name, resource)


def _parse(scan, scope, raw, name, resource):
    cal = Calendar.from_ical(raw)
    if cal.name != "VCALENDAR":
        raise Problem("Expected VCALENDAR")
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
            f"{k}: {v.to_ical().decode(errors='replace') if hasattr(v, 'to_ical') else v}"
            for k, v in e.property_items()
            if k not in ("BEGIN", "END", "ATTACH")
        )

    repeating_tasks = {
        str(e["UID"]) for e in cal.walk("VTODO") if e.get("RRULE") or e.get("RDATE")
    }
    for e in cal.walk():
        if e.name not in {"VEVENT", "VTODO", "VJOURNAL", "VFREEBUSY"}:
            continue
        if known(scan, scope, key(e)) and not pending_downloads(scan, scope, key(e)):
            continue
        title = str(e.get("SUMMARY") or e.name)
        due = event_date(e, "DUE")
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
    today = datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    for e in recurring_ical_events.of(cal).between(
        today - timedelta(days=1), today + timedelta(days=91)
    ):
        occurrence = "occurrence/" + key(e) + "/" + stamp(event_date(e, "DTSTART"))
        if known(scan, scope, occurrence):
            continue
        scan.put(
            scope,
            occurrence,
            "event",
            str(e.get("SUMMARY") or "Event"),
            text(e),
            calendar_link(e),
            channel=name,
            due=event_date(e, "DTSTART"),
            state=str(e.get("STATUS", "")).lower(),
        )
    if repeating_tasks:
        for e in recurring_ical_events.of(cal, components=("VTODO",)).between(
            today - timedelta(days=1), today + timedelta(days=91)
        ):
            if str(e["UID"]) in repeating_tasks:
                due = event_date(e, "DUE") or event_date(e, "DTSTART")
                occurrence = "occurrence/" + key(e) + "/" + stamp(due)
                if known(scan, scope, occurrence):
                    continue
                scan.put(
                    scope,
                    occurrence,
                    "calendar task",
                    str(e.get("SUMMARY") or "Task"),
                    text(e),
                    calendar_link(e),
                    channel=name,
                    due=due,
                    state=str(e.get("STATUS", "")).lower(),
                )


def sync_web(scan, creds):
    from ..yandex_web import BASE, bootstrap, model

    api = Api(BASE["yandex"], creds)
    try:
        config, docs = bootstrap(api)
        layers = next(
            (
                doc["get-user-layers"]["layers"]
                for doc in docs
                if "get-user-layers" in doc
            ),
            None,
        )
        if layers is None:
            layers = model(api, config, "get-user-layers", {})["layers"]
        scopes = set()
        for layer in layers:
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
                    )["token"]
                    with api.request(
                        "GET",
                        "/export/ics.xml",
                        params={"private_token": token, "tz_id": "Europe/Moscow"},
                    ) as r:
                        parse(scan, scope, r.content, layer["name"])
                    if previous == scan.problem_count:
                        scan.complete(scope)
                else:
                    # Shared layers can expose only a date-range view through the web client.
                    day = datetime.now(ZONE).date()
                    start = day - timedelta(days=365)
                    end = day + timedelta(days=365)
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
                        for e in result["events"]:
                            from ..common import render

                            id = str(e["id"])
                            if known(scan, scope, id + "/" + str(e.get("start", ""))):
                                continue
                            scan.put(
                                scope,
                                id + "/" + str(e.get("start", "")),
                                "event",
                                e.get("name") or "Event",
                                render(e),
                                "https://calendar.yandex.ru/event/" + id,
                                channel=layer["name"],
                                due=e.get("start"),
                            )
                        start = until
                    scan.complete(scope)
                    scan.issue(
                        scope,
                        "Shared Calendar date-range view covers the previous and next 365 days. Connect via CalDAV for the full collection",
                    )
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
        for i, url in enumerate(creds["feeds"], 1):
            # The URL may contain a private subscription token. Store only an opaque identifier.
            scope = "feed/" + hashlib.sha256(url.encode()).hexdigest()[:20]
            scopes.add(scope)
            with scan.guard(scope):
                previous = scan.problem_count
                validate_feed(url)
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
            for href, name in calendars(api, creds["username"]).items():
                scope = "calendar/" + hashlib.sha256(href.encode()).hexdigest()[:20]
                scopes.add(scope)
                with scan.guard(scope):
                    report = '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR"/></c:filter></c:calendar-query>'
                    previous = scan.problem_count
                    for r in request_xml(api, "REPORT", href, 1, report):
                        resource = hashlib.sha256(
                            r.findtext("d:href", "", NS).encode()
                        ).hexdigest()[:20]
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
                        scan.complete(scope)
        finally:
            api.http.close()
    if not scan.problem_count and not getattr(scan, "new_only", False):
        for (old,) in list(
            scan.db.execute("SELECT DISTINCT scope FROM records WHERE source='yandex'")
        ):
            if old not in scopes:
                scan.complete(old)
