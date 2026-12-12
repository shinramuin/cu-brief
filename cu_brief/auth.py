"""Interactive credentials live in the desktop Secret Service."""

import json
import os
import shutil
import sys
from pathlib import Path

from .common import LMS_HOSTS, PROXY, SOURCES, TIME, Api, Problem


def collection():
    import secretstorage

    try:
        bus = secretstorage.dbus_init()
        return secretstorage.get_default_collection(bus)
    except Exception:  # noqa: BLE001 - hide platform keyring error details
        raise Problem(
            "Desktop keyring unavailable. Run in your signed-in GNOME session"
        ) from None


class MissingCredentials(Problem):
    pass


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


def credentials(source):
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


ACCOUNT_SERVICES = ("lms", "time", "mail", "yandex")


def account_status():
    from concurrent.futures import ThreadPoolExecutor

    def check(source):
        try:
            data = credentials(source)
            if source == "yandex" and "cookie" not in data:
                return "alternate"
            return "ok" if verify_session(source, data, pull=True) else "signin"
        except MissingCredentials:
            return "missing"
        except Problem as exc:
            message = str(exc).lower()
            if "http 401" in message or "yandex session expired" in message:
                return "signin"
            if "keyring" in message:
                return "keyring"
            return "unavailable"
        except Exception:  # noqa: BLE001 - isolate independent account probes
            return "unavailable"

    with ThreadPoolExecutor(max_workers=len(ACCOUNT_SERVICES)) as pool:
        return dict(
            zip(ACCOUNT_SERVICES, pool.map(check, ACCOUNT_SERVICES), strict=True)
        )


def university(source):
    sources = {
        "account": ACCOUNT_SERVICES,
        "cu": ["lms", "time"],
        "yandex": ["mail", "yandex"],
    }.get(source, [source])
    pending = []
    for current in sources:
        try:
            stored = credentials(current)
        except MissingCredentials:
            pending.append(current)
            continue
        if (
            current == "yandex"
            and "cookie" not in stored
            and ("feeds" in stored or ("username" in stored and "password" in stored))
        ):
            print(
                "Keeping the configured Calendar feed or CalDAV connection.",
                flush=True,
            )
            continue
        try:
            valid = verify_session(current, stored)
        except Problem as exc:
            detail = str(exc).lower()
            if "http 401" not in detail and "session expired" not in detail:
                raise
            valid = False
        if valid:
            print("Reused verified sign-in for " + current, flush=True)
        else:
            pending.append(current)
    if pending:
        _browser_signin(pending)


def _browser_signin(sources):
    import subprocess

    import playwright

    driver = Path(playwright.__file__).parent / "driver"
    package = driver / "package"
    node = os.getenv("PLAYWRIGHT_NODEJS_PATH")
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
        raise Problem("Browser sign-in needs the Playwright Node runtime or Node.js")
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
            if current not in sources:
                raise Problem("Unexpected browser sign-in source")
            try:
                valid = verify_session(current, message["data"])
            except (OSError, ValueError, Problem):
                valid = False
            if valid:
                save(current, message["data"])
                verified.add(current)
                print("Verified sign-in for " + current, flush=True)
            elif not last_result.get(current):
                print(
                    "Waiting for an authenticated " + current + " API response.",
                    flush=True,
                )
                last_result[current] = True
            proc.stdin.write(("verified" if valid else "pending") + "\n")
            proc.stdin.flush()
        if proc.wait() or verified != set(sources):
            raise Problem(
                "Browser sign-in did not finish. Check the browser, CU access or session timeout"
            )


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
