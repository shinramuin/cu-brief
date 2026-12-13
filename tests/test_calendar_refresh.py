"""A partial Calendar inventory must never be treated as a successful reconciliation."""

import hashlib
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from cu_brief import jobs, yandex_web
from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.sources import yandex

OWNER = {"id": 7, "name": "University", "isOwner": True}
EMPTY = b"BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR"


def feed(*events):
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\n"
        + "".join(f"BEGIN:VEVENT\n{fields}\nEND:VEVENT\n" for fields in events)
        + "END:VCALENDAR"
    ).encode()


class CalendarRefresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Archive(tmp.name)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        self.creds = {"cookie": "fixture"}
        self.api = Mock()
        self.inventory = {"layers": [OWNER]}
        self.docs = [{"get-user-layers": self.inventory}]
        self.model = self.enterContext(
            patch.object(yandex_web, "model", side_effect=self.answer)
        )
        self.enterContext(patch.object(yandex, "Api", return_value=self.api))
        self.enterContext(
            patch.object(yandex_web, "bootstrap", return_value=({}, self.docs))
        )
        self.events = {"events": []}
        self.export = EMPTY
        self.api.request.side_effect = lambda *_a, **_kw: nullcontext(
            Mock(content=self.export)
        )
        self.seed()

    def answer(self, _api, _config, name, params):
        if name == "get-user-layers":
            return self.inventory
        if name == "get-events":
            return self.events
        if name == "do-obtain-layer-private-token":
            return {"token": "fixture"}
        raise AssertionError(name)

    def seed(self, scope="layer/7", key="before", due=""):
        scan = self.a.start("yandex")
        scan.put(scope, key, "event", "Previously saved", due=due)
        scan.finish()
        self.db.execute("UPDATE runs SET success='earlier' WHERE source='yandex'")

    def sync(self, *, new_only=False):
        with patch.object(jobs, "credentials", return_value=self.creds):
            return jobs.sync(self.a, ["yandex"], new_only=new_only)

    def retained(self):
        self.assertTrue(
            self.db.execute("SELECT id FROM records WHERE key='before'").fetchone()
        )
        result, success = self.db.execute(
            "SELECT result,success FROM runs WHERE source='yandex'"
        ).fetchone()
        self.assertIn(result, ("partial", "failed"))
        self.assertEqual(success, "earlier")

    def test_invalid_calendar_list_cannot_remove_any_events_or_advance_success(self):
        for bad in (
            {"layers": []},
            {"layers": {}},
            {"layers": [OWNER, dict(OWNER, id="7")]},
            {"layers": [OWNER, dict(OWNER, id="")]},
            {"layers": [OWNER, dict(OWNER, id=True)]},
            {"layers": [OWNER], "hasMore": True},
            {"layers": [OWNER], "total": 2},
        ):
            with self.subTest(bad=bad):
                self.inventory = bad
                self.docs[:] = [{"get-user-layers": bad}]
                self.assertFalse(self.sync())
                self.retained()
                self.api.request.assert_not_called()

    def test_bootstrap_missing_previous_layer_rechecks_inventory_once(self):
        self.docs[:] = [{"get-user-layers": {"layers": [dict(OWNER, id=8)]}}]
        self.export = feed("UID:one\nDTSTART:20200102T180000Z\nSUMMARY:Seminar")
        self.assertTrue(self.sync())
        self.model.assert_any_call(self.api, {}, "get-user-layers", {})
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.a.search("Seminar")[0]["scope"], "layer/7")

    def test_authoritative_empty_calendar_still_clears_removed_events(self):
        self.seed("layer/8", "removed")
        self.assertTrue(self.sync())
        self.assertFalse(self.a.search("Previously saved"))

    def test_invalid_private_feed_configuration_cannot_clear_the_archive(self):
        url = "https://calendar.yandex.ru/export/ics.xml"
        for urls in ([], "", {}, [url, url], [url, ""]):
            with (
                self.subTest(urls=urls),
                patch.object(
                    yandex, "session", side_effect=Problem("Should not fetch")
                ) as session,
            ):
                self.creds = {"feeds": urls}
                self.assertFalse(self.sync())
                self.retained()
                session.assert_not_called()

    def test_incomplete_icals_are_rejected_before_records_change(self):
        first = "UID:one\nDTSTART:20200102T180000Z\nSUMMARY:Seminar"
        for fields in (
            first,
            "UID:two\nDTSTART:broken",
            "UID:two\nDTSTART:20200103T180000Z\nDTEND:badtime",
            "UID:two\nDTSTART:20200103T180000Z\nDTSTART:20200105T180000Z",
            "UID:two\nDTSTART:20200103T180000Z\nRRULE:broken",
            "UID:two\nSUMMARY:Nowhere",
            "UID:\nDTSTART:20200103T180000Z",
        ):
            with self.subTest(fields=fields):
                self.export = feed(first, fields)
                self.assertFalse(self.sync())
                self.retained()
                self.assertFalse(self.a.search("Seminar"))

    def test_shared_ranges_need_complete_event_lists_and_valid_starts(self):
        self.inventory["layers"] = [dict(OWNER, isOwner=False)]
        for result in (
            {"events": [], "hasMore": True},
            {"events": {}},
            {"events": [{"id": "one", "start": "invalid"}]},
            {"events": [{"id": ""}]},
        ):
            with self.subTest(result=result):
                self.events = result
                self.assertFalse(self.sync())
                self.retained()
                self.assertEqual(self.model.call_count, 1)
                self.model.reset_mock()

    def test_limited_shared_view_preserves_records_outside_coverage(self):
        today = datetime.now(yandex.ZONE).date()
        self.seed(key="before", due=today - timedelta(days=400))
        self.seed(key="removed", due=today)
        self.inventory["layers"] = [dict(OWNER, isOwner=False)]
        self.events = {
            "events": [{"id": "workshop", "start": str(today), "name": "Workshop"}]
        }
        self.assertFalse(self.sync())  # bounded shared collection
        self.retained()
        self.assertFalse(
            self.db.execute("SELECT id FROM records WHERE key='removed'").fetchone()
        )
        self.assertEqual(len(self.a.search("Workshop")), 1)

    def test_missing_duplicate_or_external_report_hrefs_block_caldav_reconciliation(
        self,
    ):
        self.creds = {"username": "student@example.org"}
        scope = "calendar/" + hashlib.sha256(b"/home/cu/").hexdigest()[:20]
        for paths in (
            [""],
            ["/home/cu/one", "/home/cu/one"],
            ["https://example.org/event"],
        ):
            self.seed(scope)
            responses = [
                yandex.ET.fromstring(
                    f'<d:response xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:href>{path}</d:href><d:propstat><d:prop><c:calendar-data>{EMPTY.decode()}</c:calendar-data></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
                )
                for path in paths
            ]
            with (
                self.subTest(paths=paths),
                patch.object(yandex, "dav_client", return_value=self.api),
                patch.object(
                    yandex, "calendars", return_value={"/home/cu/": "Calendar"}
                ),
                patch.object(yandex, "request_xml", return_value=responses),
            ):
                self.assertFalse(self.sync())
                self.assertTrue(
                    self.db.execute(
                        "SELECT id FROM records WHERE scope=? AND key='before'",
                        (scope,),
                    ).fetchone()
                )

    def test_bad_ical_generates_recognizable_calendar_diagnostic(self):
        self.export = b"<html>Interruption</html>"
        self.assertFalse(self.sync())
        self.retained()
        self.assertEqual(
            self.db.execute("SELECT detail FROM issues").fetchone()[0],
            "Calendar returned invalid event data",
        )

    def test_missing_permission_indicator_cannot_overwrite_owned_records(self):
        self.inventory["layers"] = [{"id": 7, "name": "Abbreviated"}]
        self.seed(due=datetime.now(yandex.ZONE))
        self.assertFalse(self.sync())
        self.retained()

    def test_multiple_calendars_reconcile_independently_on_bad_exports(self):
        self.seed("layer/8", "other")
        self.inventory["layers"] = [OWNER, dict(OWNER, id=8)]
        self.api.request.side_effect = [
            nullcontext(Mock(content=b"<html>Interruption</html>")),
            nullcontext(
                Mock(content=feed("UID:two\nDTSTART:20200102T180000Z\nSUMMARY:Seminar"))
            ),
        ]
        self.assertFalse(self.sync())
        self.retained()
        self.assertFalse(
            self.db.execute("SELECT id FROM records WHERE key='other'").fetchone()
        )
        self.assertEqual(self.a.search("Seminar")[0]["scope"], "layer/8")

    def test_missing_resourcetype_on_one_caldav_collection_stops_cleanup(self):
        self.creds = {"username": "student@example.org"}
        xml = '<d:response xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:href>{}</d:href><d:propstat><d:prop>{}</d:prop><d:status>HTTP/1.1 {} </d:status></d:propstat></d:response>'
        principal = yandex.ET.fromstring(
            xml.format(
                "/principals/user",
                "<c:calendar-home-set><d:href>/home/</d:href></c:calendar-home-set>",
                200,
            )
        )
        calendar = yandex.ET.fromstring(
            xml.format(
                "/home/one", "<d:resourcetype><c:calendar/></d:resourcetype>", 200
            )
        )
        denied = yandex.ET.fromstring(xml.format("/home/other", "", 403))
        with (
            patch.object(yandex, "dav_client", return_value=self.api),
            patch.object(
                yandex, "propfind", side_effect=[[principal], [calendar, denied]]
            ),
            patch.object(yandex, "request_xml", return_value=[]) as report,
        ):
            self.assertFalse(self.sync())
            self.retained()
            report.assert_not_called()
