"""The desktop sees an allowlist of sign-in events, never provider data."""

import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from cu_brief import auth, cli
from cu_brief.common import Problem, SessionExpired


class ConnectionProgressTest(unittest.TestCase):
    def command(self, source="account"):
        stream = io.StringIO()
        errors = io.StringIO()
        with (
            patch.object(
                sys, "argv", ["cu-brief", "connect", source, "--progress-json"]
            ),
            redirect_stdout(stream),
            redirect_stderr(errors),
        ):
            status = cli.main()
        self.assertNotIn("sensitive", stream.getvalue())
        self.assertNotIn("sensitive", errors.getvalue())
        events = [json.loads(row) for row in stream.getvalue().splitlines()]
        self.assertTrue(all(set(e) == {"source", "stage"} for e in events))
        self.assertTrue(all(e["source"] in auth.ACCOUNT_SERVICES for e in events))
        return status, [(e["source"], e["stage"]) for e in events]

    def test_existing_sign_in_checks_each_source_without_starting_a_browser(self):
        def stored(key):
            return (
                {"feeds": ["sensitive"]} if key == "yandex" else {"cookie": "sensitive"}
            )

        with (
            patch.object(auth, "credentials", side_effect=stored),
            patch.object(auth, "verify_session", return_value=True),
            patch.object(auth, "_browser_signin") as browser,
        ):
            status, events = self.command()
        browser.assert_not_called()
        self.assertEqual(status, 0)
        self.assertEqual(
            [key for key, stage in events if stage == "checking"],
            list(auth.ACCOUNT_SERVICES),
        )
        for key in auth.ACCOUNT_SERVICES:
            self.assertEqual(
                [stage for source, stage in events if source == key],
                ["checking", "alternate" if key == "yandex" else "reused"],
            )

    def test_saved_session_probes_overlap_but_vault_events_and_browser_stay_serial(
        self,
    ):
        owner = threading.get_ident()
        together = threading.Barrier(3, timeout=3)
        finish_lms = threading.Event()
        events = []
        probed = []

        def vault(key):
            self.assertEqual(threading.get_ident(), owner)
            if key == "mail":
                raise auth.MissingCredentials()
            return {"cookie": key}

        def verify(key, data, *, pull):
            self.assertEqual(data["cookie"], key)
            self.assertTrue(pull)
            together.wait()
            probed.append(key)
            if key == "lms":
                self.assertTrue(finish_lms.wait(3))
                raise SessionExpired("sensitive")
            return key == "yandex"

        def report(key, stage):
            self.assertEqual(threading.get_ident(), owner)
            events.append((key, stage))
            if (key, stage) == ("time", "needed"):
                finish_lms.set()

        def browser(keys, *, progress):
            self.assertEqual(threading.get_ident(), owner)
            self.assertCountEqual(probed, ["lms", "time", "yandex"])
            self.assertIn(("yandex", "reused"), events)
            self.assertEqual(keys, ["lms", "time", "mail"])
            self.assertIs(progress, report)

        with (
            patch.object(auth, "credentials", side_effect=vault),
            patch.object(auth, "verify_session", side_effect=verify),
            patch.object(auth, "_browser_signin", side_effect=browser) as launch,
        ):
            auth.university("account", progress=report)
        self.assertEqual(launch.call_count, 1)
        self.assertLess(
            events.index(("time", "needed")), events.index(("lms", "needed"))
        )

    def process(self, code, payload):
        proc = Mock()
        proc.stdin = io.StringIO()
        proc.stdout = [
            json.dumps({"source": key, "data": {"cookie": value}}) + "\n"
            for key, value in payload
        ]
        proc.wait.return_value = code
        patcher = self.enterContext(patch("subprocess.Popen"))
        patcher.return_value.__enter__.return_value = proc
        return proc

    def test_damaged_saved_session_only_reconnects_that_service_after_explicit_signin(
        self,
    ):
        good = {"base": "https://my.cu.ru", "cookie": "sample", "agent": "example"}

        def vault(key):
            if key == "mail":
                raise json.JSONDecodeError("sensitive", "", 0)
            if key == "yandex":
                return {"feeds": []}
            return good

        with (
            patch.object(auth, "_stored", side_effect=vault),
            patch.object(auth, "verify_session", return_value=True),
            patch.object(auth, "_browser_signin") as browser,
            patch.object(auth, "save") as save,
        ):
            self.assertEqual(
                auth.account_status(),
                {"lms": "ok", "time": "ok", "mail": "signin", "yandex": "signin"},
            )
            browser.assert_not_called()
            status, events = self.command()
            self.assertEqual(status, 0)
            self.assertIn(("mail", "needed"), events)
            self.assertIn(("lms", "reused"), events)
            self.assertIn(("time", "reused"), events)
            browser.assert_called_once()
            self.assertEqual(browser.call_args.args[0], ["mail", "yandex"])
            save.assert_not_called()

    def test_only_complete_web_or_calendar_profiles_are_reused(self):
        for value in (
            None,
            "sensitive",
            [],
            {},
            {"cookie": "sensitive"},
            {"feeds": [None]},
            {"username": "sample", "password": ""},
        ):
            with (
                self.subTest(kind=type(value).__name__),
                patch.object(auth, "_stored", return_value=value),
                patch.object(auth, "verify_session") as probe,
            ):
                self.assertEqual(set(auth.account_status().values()), {"signin"})
                probe.assert_not_called()
        for value in (
            {"feeds": ["saved"]},
            {"username": "example", "password": "example"},
        ):
            with patch.object(auth, "_stored", return_value=value):
                self.assertEqual(auth.account_status()["yandex"], "alternate")
                self.assertEqual(auth.account_status()["mail"], "signin")

    def test_one_unavailable_service_preserves_other_sign_ins_and_keeps_good_results(
        self,
    ):
        def credentials(key):
            if key == "time":
                raise auth.MissingCredentials()
            return {"cookie": "sensitive-stored"}

        def verify(key, data, pull):
            self.assertTrue(pull)
            if key == "lms":
                raise Problem("provider failure: sensitive")
            if key == "mail" and data["cookie"] == "sensitive-stored":
                raise SessionExpired("sensitive")
            return data["cookie"] != "sensitive-pending"

        proc = self.process(
            0,
            [
                ("time", "sensitive-pending"),
                ("time", "sensitive-pending"),
                ("time", "sensitive-ok"),
                ("mail", "sensitive-ok"),
            ],
        )
        with (
            patch.object(auth, "credentials", side_effect=credentials),
            patch.object(auth, "verify_session", side_effect=verify),
            patch.object(auth, "save") as save,
        ):
            status, events = self.command()
        self.assertNotEqual(status, 0)
        self.assertEqual([x.args[0] for x in save.call_args_list], ["time", "mail"])
        self.assertIn(("lms", "unavailable"), events)
        self.assertIn(("yandex", "reused"), events)
        self.assertEqual(
            events[-5:],
            [
                ("time", "browser"),
                ("time", "waiting"),
                ("time", "verified"),
                ("mail", "browser"),
                ("mail", "verified"),
            ],
        )
        self.assertEqual(
            proc.stdin.getvalue().splitlines()[1:],
            ["pending", "pending", "verified", "verified"],
        )

    def test_no_browser_after_keyring_failure_and_no_raw_failure_in_logs(self):
        for message, stage in (
            ("Desktop keyring is locked", "keyring"),
            ("Desktop keyring unavailable or locked", "store"),
            ("sensitive unexpected failure", "failed"),
        ):
            with (
                self.subTest(stage=stage),
                patch.object(
                    auth, "credentials", side_effect=Problem(message)
                ) as creds,
                patch.object(auth, "_browser_signin") as browser,
            ):
                status, events = self.command("mail")
                self.assertEqual(creds.call_count, 1)
                browser.assert_not_called()
                self.assertNotEqual(status, 0)
                self.assertEqual(events[-1], ("mail", stage))

    def test_interrupted_browser_reports_real_stage_without_leaking_input(self):
        for code, stage in (
            (11, "runtime"),
            (12, "navigation"),
            (13, "closed"),
            (14, "timeout"),
            (1, "failed"),
        ):
            with self.subTest(code=code):
                self.process(code, [])
                with (
                    patch.object(
                        auth, "credentials", side_effect=auth.MissingCredentials()
                    ),
                    patch.object(auth, "save") as save,
                ):
                    status, events = self.command("lms")
                self.assertEqual(events[-2:], [("lms", "browser"), ("lms", stage)])
                self.assertNotEqual(status, 0)
                save.assert_not_called()

    def test_out_of_order_browser_response_is_rejected_without_writing(self):
        self.process(0, [("mail", "sensitive")])
        with (
            patch.object(auth, "credentials", side_effect=auth.MissingCredentials()),
            patch.object(auth, "verify_session", return_value=True),
            patch.object(auth, "save") as save,
        ):
            status, events = self.command()
        self.assertNotEqual(status, 0)
        self.assertEqual(events[-1], ("lms", "failed"))
        save.assert_not_called()

    def test_saving_a_session_can_fail_after_browser_verification(self):
        self.process(0, [("lms", "sensitive")])
        with (
            patch.object(auth, "credentials", side_effect=auth.MissingCredentials()),
            patch.object(auth, "verify_session", return_value=True),
            patch.object(auth, "save", side_effect=PermissionError("sensitive")),
        ):
            status, events = self.command("lms")
        self.assertNotEqual(status, 0)
        self.assertEqual(events[-1], ("lms", "store"))
        self.assertNotIn(("lms", "verified"), events)

    def test_non_browser_services_cannot_open_via_the_desktop_protocol(self):
        with (
            patch.object(auth, "save") as save,
            patch.object(auth, "_browser_signin") as browser,
        ):
            status, events = self.command("handlog")
        self.assertNotEqual(status, 0)
        self.assertEqual(events, [])
        save.assert_not_called()
        browser.assert_not_called()

    def test_unavailable_store_and_locked_store_have_distinct_statuses(self):
        for msg, expected in (
            ("Desktop keyring unavailable or locked", "store"),
            ("Desktop keyring is locked", "keyring"),
        ):
            with patch.object(auth, "credentials", side_effect=Problem(msg)):
                self.assertEqual(set(auth.account_status().values()), {expected})
