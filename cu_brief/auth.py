"""Interactive credentials live in the desktop Secret Service."""

import json
import os
import shutil
import sys
from pathlib import Path

from .common import (
    LMS_HOSTS,
    PROXY,
    SOURCES,
    TIME,
    Api,
    MissingCredentials,
    Problem,
    SessionExpired,
    UnreadableCredentials,
)

ACCOUNT_SERVICES = ("lms", "time", "mail", "yandex")


def collection():
    import secretstorage

    try:
        bus = secretstorage.dbus_init()
        return secretstorage.get_default_collection(bus)
    except Exception:  # noqa: BLE001 - hide platform keyring error details
        raise Problem(
            "Desktop keyring unavailable. Run in your signed-in GNOME session"
        ) from None


def configured_sources():
    if sys.platform in ("win32", "darwin"):
        from . import native_store

        return [s for s in SOURCES if native_store.has(s)]
    coll = collection()
    return [
        s
        for s in SOURCES
        if next(iter(coll.search_items({"application": "cu-brief", "source": s})), None)
    ]


def _stored(source):
    if sys.platform in ("win32", "darwin"):
        from . import native_store

        data = native_store.read(source)
        if data is None:
            raise MissingCredentials(f"Account setup needed: cu-brief connect {source}")
        return data
    items = collection().search_items({"application": "cu-brief", "source": source})
    item = next(iter(items), None)
    if item is None:
        raise MissingCredentials(f"Account setup needed: cu-brief connect {source}")
    if item.is_locked():
        raise Problem("Desktop keyring is locked")
    return json.loads(item.get_secret())


def _present(value):
    return isinstance(value, str) and bool(value.strip())


def _calendar_alternate(source, stored):
    if source != "yandex" or "cookie" in stored:
        return False
    if "feeds" in stored:
        feeds = stored["feeds"]
        return isinstance(feeds, list) and bool(feeds) and all(map(_present, feeds))
    return _present(stored.get("username")) and _present(stored.get("password"))


def credentials(source):
    try:
        data = _stored(source)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise UnreadableCredentials() from None
    if source in ACCOUNT_SERVICES and not (
        isinstance(data, dict)
        and (
            _calendar_alternate(source, data)
            or all(_present(data.get(k)) for k in ("base", "cookie", "agent"))
        )
    ):
        raise UnreadableCredentials()
    return data


def save(source, data):
    if sys.platform in ("win32", "darwin"):
        from . import native_store

        native_store.write(source, data)
        return
    coll = collection()
    if coll.is_locked() and coll.unlock():
        raise Problem("Desktop keyring is locked")
    coll.create_item(
        "CU Brief · " + source,
        {"application": "cu-brief", "source": source},
        json.dumps(data).encode(),
        replace=True,
    )


def verify_session(source, data, *, pull=False):
    if source in ("mail", "yandex"):
        from .yandex_web import authorized

        return authorized(source, data, pull=pull)
    if data["base"] not in (
        {"https://" + h for h in LMS_HOSTS} if source == "lms" else {TIME}
    ):
        raise Problem("Unexpected site in sign-in")
    api = Api(data["base"], data)
    try:
        if source == "time":
            result = api.json("/api/v4/users/me")
            if not isinstance(result, dict) or not result.get("id"):
                raise Problem("Unexpected Time identity response")
            if pull and not isinstance(
                api.json(f"/api/v4/users/{result['id']}/channels"), list
            ):
                raise Problem("Unexpected Time channel list")
        else:
            from .sources.lms import rows

            try:
                rows(api.json("/api/micro-lms/courses/student", limit=1))
            except Problem as exc:
                if "HTTP 404" not in str(exc):
                    raise
                user = api.json("/api/micro-lms/students/me")
                if not isinstance(user, dict) or not any(
                    user.get(k) for k in ("id", "studentId", "userId")
                ):
                    raise Problem("Unexpected LMS identity response") from None
        return True
    finally:
        api.http.close()


def _storage_state(exc):
    if "keyring" in str(exc).casefold():
        return "keyring" if str(exc).endswith("keyring is locked") else "store"
    return None


def _requires_sign_in(exc):
    # Older probes return plain Problems. Only a confirmed account rejection
    # should open a browser, never a generic redirect or a service outage.
    return (
        isinstance(exc, SessionExpired)
        or "HTTP 401" in str(exc)
        or str(exc).startswith("Yandex session expired")
    )


def account_status():
    from concurrent.futures import ThreadPoolExecutor

    def check(source):
        try:
            data = credentials(source)
            if _calendar_alternate(source, data):
                return "alternate"
            return "ok" if verify_session(source, data, pull=True) else "signin"
        except UnreadableCredentials:
            return "signin"
        except MissingCredentials:
            return "missing"
        except Problem as exc:
            if _requires_sign_in(exc):
                return "signin"
            return _storage_state(exc) or "unavailable"
        except Exception:  # noqa: BLE001 - isolate independent account probes
            return "unavailable"

    with ThreadPoolExecutor(max_workers=len(ACCOUNT_SERVICES)) as pool:
        return dict(
            zip(ACCOUNT_SERVICES, pool.map(check, ACCOUNT_SERVICES), strict=True)
        )


def _services(source):
    return {
        "account": ACCOUNT_SERVICES,
        "cu": ["lms", "time"],
        "yandex": ["mail", "yandex"],
    }.get(source, [source])


class BrowserFailure(Problem):
    def __init__(self, status):
        self.stage, hint = {
            11: ("runtime", "Could not start the sign-in browser"),
            12: ("navigation", "Could not load the service sign-in page"),
            13: ("closed", "The sign-in window was closed"),
            14: ("timeout", "Browser sign-in timed out"),
        }.get(status, ("failed", "Browser sign-in did not finish"))
        super().__init__(hint)


def connect_progress(source, publish):
    """Only status codes cross the desktop pipe. Never echo a browser response."""
    services = _services(source)
    if any(key not in ACCOUNT_SERVICES for key in services):
        raise Problem("Progress reports are only available for CU sign-in")
    current = services[0]
    failed = False

    def emit(key, stage):
        nonlocal current, failed
        if key not in services or stage not in (
            "checking",
            "reused",
            "alternate",
            "needed",
            "browser",
            "waiting",
            "verified",
            "unavailable",
            "keyring",
            "store",
            "runtime",
            "navigation",
            "closed",
            "timeout",
            "failed",
        ):
            raise Problem("Unknown sign-in stage")
        current = key
        failed |= stage == "unavailable"
        publish({"source": key, "stage": stage})

    try:
        university(source, progress=emit)
    except BrowserFailure as exc:
        emit(current, exc.stage)
    except (ImportError, FileNotFoundError, PermissionError):
        emit(current, "runtime")
    except Exception as exc:  # noqa: BLE001 - never include private diagnostics in progress
        emit(current, _storage_state(exc) or "failed")
    else:
        return not failed
    return False


def _report(progress, source, stage, text=""):
    if progress is not None:
        progress(source, stage)
    elif text:
        print(text, flush=True)


def university(source, *, progress=None):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    sources = _services(source)
    pending = set()
    unavailable = {}
    checks = {}
    # Only the independent read requests can overlap. Keep vault access,
    # progress output and the single browser on the coordinating thread.
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        for current in sources:
            _report(progress, current, "checking")
            try:
                stored = credentials(current)
            except MissingCredentials:
                pending.add(current)
                _report(progress, current, "needed")
                continue
            if _calendar_alternate(current, stored):
                _report(
                    progress,
                    current,
                    "alternate",
                    "Keeping the configured Calendar feed or CalDAV connection.",
                )
                continue
            checks[pool.submit(verify_session, current, stored, pull=True)] = current

        for probe in as_completed(checks):
            current = checks[probe]
            try:
                valid = probe.result()
            except (Problem, OSError, ValueError) as exc:
                if not _requires_sign_in(exc):
                    # An outage neither invalidates saved access nor starts a login.
                    unavailable[current] = exc
                    _report(progress, current, "unavailable")
                    continue
                valid = False
            if valid:
                _report(
                    progress,
                    current,
                    "reused",
                    "Reused verified sign-in for " + current,
                )
            else:
                pending.add(current)
                _report(progress, current, "needed")

    if pending:
        # Keep the SSO tab order stable even if a later service replied first.
        ordered = [key for key in sources if key in pending]
        if progress is None:
            _browser_signin(ordered)
        else:
            _browser_signin(ordered, progress=progress)
    if unavailable and progress is None:
        raise next(unavailable[key] for key in sources if key in unavailable)


def _browser_signin(sources, *, progress=None):
    import subprocess

    _report(progress, sources[0], "browser")
    import playwright

    driver = Path(playwright.__file__).parent / "driver"
    package = driver / "package"
    node = os.getenv("PLAYWRIGHT_NODEJS_PATH")
    if not node and sys.platform == "linux" and Path("/etc/NIXOS").is_file():
        # A direct CLI launch can be outside nix-shell. The generic Linux
        # binary may exist even when the host cannot load it.
        node = shutil.which("node")
    if not node:
        bundled = driver / ("node.exe" if os.name == "nt" else "node")
        node = str(bundled) if bundled.is_file() else shutil.which("node")
    chrome = (
        os.getenv("CU_CHROME")
        or shutil.which("google-chrome")
        or shutil.which("chromium")
    )
    if not chrome:
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        ]
        if os.name == "nt":
            candidates = [
                Path(os.environ[key]) / sub
                for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")
                if key in os.environ
                for sub in (
                    "Google/Chrome/Application/chrome.exe",
                    "Microsoft/Edge/Application/msedge.exe",
                )
            ]
        chrome = next((str(path) for path in candidates if path.is_file()), "")
    if not node:
        raise BrowserFailure(11)
    if progress is None:
        print("Opening the browser for " + ", ".join(sources) + ".", flush=True)
    with subprocess.Popen(
        [
            node,
            str(Path(__file__).with_name("signin.cjs")),
            str(package),
            chrome,
            *sources,
        ],
        stdout=subprocess.PIPE,
        stdin=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        proc.stdin.write(json.dumps({"proxy": PROXY}) + "\n")
        proc.stdin.flush()
        last_result = {}
        verified = set()
        for line in proc.stdout:
            message = json.loads(line)
            current = message["source"]
            if len(verified) >= len(sources) or current != sources[len(verified)]:
                raise Problem("Unexpected browser sign-in source")
            try:
                valid = verify_session(current, message["data"], pull=True)
            except (OSError, ValueError, Problem):
                valid = False
            if valid:
                try:
                    save(current, message["data"])
                except Problem:
                    raise
                except Exception:  # noqa: BLE001 - platform vault failures can contain private details
                    raise Problem("Desktop keyring unavailable") from None
                verified.add(current)
                _report(
                    progress, current, "verified", "Verified sign-in for " + current
                )
                if len(verified) < len(sources):
                    _report(progress, sources[len(verified)], "browser")
            elif not last_result.get(current):
                _report(
                    progress,
                    current,
                    "waiting",
                    "Waiting for an authenticated " + current + " API response.",
                )
                last_result[current] = True
            proc.stdin.write(("verified" if valid else "pending") + "\n")
            proc.stdin.flush()
        code = proc.wait()
        if code or verified != set(sources):
            raise BrowserFailure(code)


def connect(source):
    if source == "handlog":
        save(source, {"enabled": True})
        print("Enabled the CU Handlog mirror for on-demand sync.")
        return
    browser_sources = ("account", "cu", *ACCOUNT_SERVICES)
    if source not in browser_sources and not sys.stdin.isatty():
        raise Problem("Open a terminal to connect an account interactively")
    if source in browser_sources:
        university(source)
    elif source == "telegram":
        import asyncio

        from .sources.telegram import authorize

        asyncio.run(authorize())
    else:
        from .sources.yandex import setup

        setup()
    print(f"Connected {source}.")
