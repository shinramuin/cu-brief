"""Fresh generated dates must not duplicate events or overwrite archived masters."""

import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.attention import attention, event_end, instant
from cu_brief.sources import yandex

SCOPE = "layer/1"


def event(uid, days=1, hour=10, *, name="Exam", extra=""):
    day = datetime.now(yandex.ZONE).date() + timedelta(days=days)
    return (
        f"BEGIN:VEVENT\nUID:{uid}\nDTSTART:{day:%Y%m%d}T{hour:02d}0000Z\nSUMMARY:{name}\n"
        f"{extra}END:VEVENT\n"
    )


def feed(*rows):
    return "BEGIN:VCALENDAR\nVERSION:2.0\n" + "".join(rows) + "END:VCALENDAR"


class CalendarAgenda(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Archive(tmp.name)
        self.db = self.a.db
        self.addCleanup(self.db.close)

    def sync(self, *rows, scope=SCOPE, resource="", full=False):
        scan = self.a.start("yandex", new_only=not full)
        yandex.parse(scan, scope, feed(*rows), "Study", resource)
        scan.complete(scope)
        self.assertTrue(scan.finish())

    def visible(self):
        return sorted(
            (r["title"], r["due"][11:16]) for r in attention(self.a)["events"]
        )

    def find(self, kind):
        return self.db.execute(
            "SELECT id,title,body,state,seen FROM records WHERE kind=? ORDER BY id",
            (kind,),
        ).fetchall()

    def test_move_then_cancel_then_reinstate_without_editing_raw_history(self):
        self.sync(event("exam"), full=True)
        initial = self.find("event")[0]["id"]
        raw = self.find("calendar entry")[0]
        self.sync(event("exam", hour=13))
        self.assertEqual(self.visible(), [("Exam", "13:00")])
        self.assertEqual(self.a.read(initial)["state"], "archived")
        self.sync(event("exam", hour=13, extra="STATUS:CANCELLED\n"))
        self.assertEqual(self.visible(), [])
        self.sync(event("exam"))
        self.assertEqual(self.visible(), [("Exam", "10:00")])
        self.assertEqual(self.a.read(initial)["state"], "")
        self.assertEqual(self.find("calendar entry")[0], raw)

    def test_same_time_room_update_preserves_identity_and_ignores_unchanged_dates(self):
        left = event("left", extra="LOCATION:Room A\n")
        right = event("right", name="Other")
        self.sync(left, right, full=True)
        first, second = self.find("event")
        self.sync(left.replace("Room A", "Room C"), right)
        self.assertEqual(self.visible(), [("Exam", "10:00"), ("Other", "10:00")])
        self.assertIn("Room C", self.a.read(first["id"])["text"])
        self.assertEqual(self.find("event")[1], second)
        self.assertIn("Room A", self.find("calendar entry")[0]["body"])

    def test_repeated_full_check_keeps_unmodified_occurrences_without_touching_them(
        self,
    ):
        first = event("left", extra="LOCATION:Room A\n")
        second = event("right", name="Withdrawn")
        self.sync(first, second, full=True)
        saved = self.find("event")[0]
        self.sync(first, full=True)
        self.assertEqual(self.find("event"), [saved])

    def test_detached_exception_moves_one_occurrence_only(self):
        repeat = event("series", extra="RRULE:FREQ=DAILY;COUNT=3\n")
        self.sync(repeat)
        day = datetime.now(yandex.ZONE).date() + timedelta(days=2)
        moved = event(
            "series", days=2, hour=15, extra=f"RECURRENCE-ID:{day:%Y%m%d}T100000Z\n"
        )
        self.sync(repeat, moved)
        self.assertEqual(
            self.visible(), [("Exam", "10:00"), ("Exam", "10:00"), ("Exam", "15:00")]
        )
        changed = repeat.replace(
            "END:VEVENT", f"EXDATE:{day:%Y%m%d}T100000Z\nEND:VEVENT"
        )
        self.sync(changed)
        self.assertEqual(self.visible(), [("Exam", "10:00"), ("Exam", "10:00")])

    def test_empty_valid_export_only_retires_its_own_occurrences(self):
        self.sync(event("a"), resource="one")
        self.sync(event("b", name="Other file"), resource="two")
        self.sync(event("c", name="Other layer"), scope="layer/2")
        self.sync(resource="one")
        self.assertEqual(
            self.visible(), [("Other file", "10:00"), ("Other layer", "10:00")]
        )
        self.assertEqual(len(self.find("calendar entry")), 3)

    def test_update_failure_rolls_back_the_whole_generated_agenda(self):
        self.sync(event("exam"))
        scan = self.a.start("yandex", new_only=True)

        def fail():
            raise RuntimeError("interrupted")

        scan.on_record = fail
        with self.assertRaises(RuntimeError):
            yandex.parse(scan, SCOPE, feed(event("exam", hour=14)), "Study")
        self.assertEqual(self.visible(), [("Exam", "10:00")])
        self.assertFalse(self.db.in_transaction)
        self.sync(event("exam", hour=14))
        self.assertEqual(self.visible(), [("Exam", "14:00")])

    def test_older_cached_feed_is_checked_once_after_upgrading(self):
        original = feed(event("exam"))
        self.sync(event("exam"), full=True)
        scan = self.a.start("yandex", new_only=True)
        scan.put(
            SCOPE,
            "occurrence//VEVENT/old/time/moved",
            "event",
            "Stale",
            due=datetime.now(yandex.ZONE) + timedelta(days=1),
        )
        today = datetime.now(yandex.ZONE).date()
        digest = yandex.hashlib.sha256(original.encode()).hexdigest()
        self.db.execute(
            "INSERT OR REPLACE INTO new_entry_cursors VALUES ('yandex',?,?)",
            (f"ics/{SCOPE}/", f"{today}/{digest}"),
        )
        yandex.parse(scan, SCOPE, original, "Study")
        self.assertEqual(self.visible(), [("Exam", "10:00")])
        with patch.object(
            yandex.Calendar, "from_ical", side_effect=AssertionError("cache missed")
        ):
            yandex.parse(scan, SCOPE, original, "Study")

    def test_full_recheck_clears_superseded_dates_and_updates_master(self):
        self.sync(event("exam"))
        self.sync(event("exam", hour=17))
        self.sync(event("exam", hour=17), full=True)
        self.assertEqual(len(self.find("event")), 1)
        self.assertIn("T170000Z", self.find("calendar entry")[0]["body"])

    def test_shared_ranges_replace_active_occurrences_only_after_all_pages_succeed(
        self,
    ):
        layer = {"id": "1", "name": "Study", "isOwner": False}
        tomorrow = datetime.now(yandex.ZONE).date() + timedelta(days=1)

        def sync(name, hour, broken=False):
            entry = {"id": 1, "name": name, "start": f"{tomorrow}T{hour:02d}:00:00Z"}
            pages = [
                {"events": [entry]},
                {"events": []} if not broken else {"events": {}},
                *[{"events": []}] * 25,
            ]
            scan = self.a.start("yandex", new_only=True)
            with (
                scan.guard(SCOPE),
                patch("cu_brief.yandex_web.model", side_effect=pages),
            ):
                yandex._shared_calendar(scan, None, None, SCOPE, layer)
            self.assertFalse(scan.finish())

        sync("One", 10)
        sync("Two", 11, broken=True)
        self.assertEqual(self.visible(), [("One", "10:00")])
        sync("Two", 11)
        self.assertEqual(self.visible(), [("Two", "11:00")])

    def test_missing_caldav_resource_expires_only_that_occurrence_and_cursor(self):
        scope = "calendar/" + yandex.hashlib.sha256(b"/home/cu/").hexdigest()[:20]
        resource = yandex.hashlib.sha256(b"/home/cu/one").hexdigest()[:20]
        self.sync(event("exam"), scope=scope, resource=resource)

        def report(rows):
            from unittest.mock import Mock

            scan = self.a.start("yandex", new_only=True)
            with (
                patch.object(yandex, "dav_client", return_value=Mock()),
                patch.object(yandex, "calendars", return_value={"/home/cu/": "Study"}),
                patch.object(yandex, "request_xml", return_value=rows),
            ):
                yandex.sync(scan, {"username": "fixture"})
            return scan.finish()

        denied = yandex.ET.fromstring(
            '<d:response xmlns:d="DAV:"><d:href>/home/cu/other</d:href><d:status>HTTP/1.1 403 Forbidden</d:status></d:response>'
        )
        self.assertFalse(report([denied]))
        self.assertEqual(self.visible(), [("Exam", "10:00")])
        self.assertTrue(report([]))
        self.assertEqual(self.visible(), [])
        self.assertEqual(len(self.find("calendar entry")), 1)
        self.sync(event("exam"), scope=scope, resource=resource)
        self.assertEqual(self.visible(), [("Exam", "10:00")])

    def test_shared_ranges_do_not_retire_archived_ical_task_records(self):
        today = datetime.now(yandex.ZONE).date()
        scan = self.a.start("yandex", new_only=True)
        scan.put(SCOPE, "/VTODO/work/", "calendar task", "Task", due=today)
        yandex.agenda.publish(
            scan, SCOPE, "Shared", [], today, today + timedelta(days=1)
        )
        self.assertEqual(self.find("calendar task")[0]["state"], "")

    def test_new_only_never_replaces_archived_master_with_generated_rows(self):
        scan = self.a.start("yandex", new_only=True)
        with self.assertRaises(ValueError):
            scan.put(SCOPE, "/VEVENT/test/", "calendar entry", "Bad", agenda=True)

    def test_completed_full_check_warms_incremental_cache_for_each_resource(self):
        raw = feed(event("exam"))
        first = self.a.start("yandex")
        for resource in ("a", "b"):
            yandex.parse(first, SCOPE, raw, "Study", resource)
        first.complete(SCOPE)
        self.assertTrue(first.finish())
        with patch.object(
            yandex.Calendar,
            "from_ical",
            side_effect=AssertionError("decoded a completed feed"),
        ):
            for resource in ("a", "b"):
                self.sync(event("exam"), resource=resource)

    def test_incomplete_feed_must_invalidate_an_older_identical_cursor(self):
        self.sync(event("exam"))
        for new_only in [True, False]:
            with self.subTest(new_only=new_only):
                scan = self.a.start("yandex", new_only=new_only)
                failed = feed(
                    event("exam", extra="LOCATION:Changed\n"),
                    event(
                        "file-" + str(new_only),
                        days=-10,
                        extra="ATTACH;ENCODING=BASE64;VALUE=BINARY:ZmlsZQ==\n",
                    ),
                )
                with patch.object(
                    yandex,
                    "attachment",
                    side_effect=lambda s, *a, **k: s.issue(SCOPE, "Incomplete file"),
                ):
                    yandex.parse(scan, SCOPE, failed, "Study")
                    self.assertFalse(scan.finish())
                self.sync(event("exam"))
                self.assertNotIn("Changed", self.find("event")[0]["body"])

    def test_floating_dates_keep_wall_times_but_legacy_archive_keys_remain_stable(self):
        value = event("floating").replace("T100000Z", "T100000")
        self.sync(value)
        row = self.db.execute(
            "SELECT due,key FROM records WHERE kind='event'"
        ).fetchone()
        self.assertTrue(row["key"].endswith("T10:00:00+03:00"))
        self.assertIsNone(datetime.fromisoformat(row["due"]).tzinfo)
        self.assertEqual(self.visible(), [("Exam", "10:00")])

    def test_explicit_zones_survive_a_change_between_start_and_end(self):
        day = datetime.now(yandex.ZONE).date() + timedelta(days=1)
        value = (
            event("local", extra=f"DTEND;TZID=Europe/Moscow:{day:%Y%m%d}T120000\n")
            .replace("DTSTART:", "DTSTART;TZID=Asia/Jakarta:")
            .replace("T100000Z", "T100000")
        )
        self.sync(value)
        row = self.db.execute(
            "SELECT due,body FROM records WHERE kind='event'"
        ).fetchone()
        self.assertTrue(row["due"].endswith("+07:00"))

        end = event_end(row["body"], instant(row["due"]))
        self.assertEqual(end.isoformat(), f"{day}T12:00:00+03:00")

    def test_source_link_for_late_utc_event_opens_correct_moscow_day(self):
        self.sync(event("late", hour=22))
        expected = datetime.now(yandex.ZONE).date() + timedelta(days=2)
        url = self.db.execute("SELECT url FROM records WHERE kind='event'").fetchone()[
            0
        ]
        self.assertTrue(url.endswith("?date=" + str(expected)))

    def test_explicit_zones_survive_daylight_saving_transition(self):

        value = (
            "BEGIN:VEVENT\nUID:shift\nDTSTART;TZID=Europe/London:20260329T003000\n"
            "DTEND;TZID=Europe/London:20260329T033000\nSUMMARY:Night\nEND:VEVENT\n"
        )
        with patch.object(
            yandex, "_today", return_value=datetime(2026, 3, 29).date(), create=True
        ):
            self.sync(value)
        row = self.db.execute(
            "SELECT due,body FROM records WHERE kind='event'"
        ).fetchone()
        self.assertIsNotNone(row)
        start = instant(row["due"])
        self.assertEqual(event_end(row["body"], start) - start, timedelta(hours=2))

    def test_day_rollover_reexpands_an_identical_feed(self):
        value = event("upcoming", days=91)
        self.sync(value)
        self.assertFalse(self.find("event"))
        tomorrow = datetime.now(yandex.ZONE).date() + timedelta(days=1)
        with patch.object(yandex, "_today", return_value=tomorrow, create=True):
            self.sync(value)
        self.assertEqual(len(self.find("event")), 1)
