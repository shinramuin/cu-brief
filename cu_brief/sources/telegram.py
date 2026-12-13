"""Read the student's chosen university Telegram channels, groups and discussions."""

import asyncio
import getpass

from python_socks import parse_proxy_url
from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession

from ..auth import save
from ..common import PROXY, Problem, render
from ..extract import attachment
from ..file_io import max_bytes
from ..library import original_path
from ..progress import checkpoint
from ..sync_modes import known


def client(data):
    proxy = parse_proxy_url(PROXY.replace("socks5h:", "socks5:")) if PROXY else None
    if proxy:
        kind, host, port, user, password = proxy
        proxy = {
            "proxy_type": kind,
            "addr": host,
            "port": port,
            "username": user,
            "password": password,
            "rdns": True,
        }
    return TelegramClient(
        StringSession(data.get("session", "")),
        int(data["api_id"]),
        data["api_hash"],
        proxy=proxy,
    )


async def authorize():
    print(
        "Use your Telegram API application from my.telegram.org. Select your university chats after sign-in."
    )
    data = {
        "api_id": getpass.getpass("Telegram API ID: ").strip(),
        "api_hash": getpass.getpass("Telegram API hash: ").strip(),
    }
    app = client(data)
    await app.connect()
    try:
        phone = getpass.getpass("Phone number with country code: ").strip()
        sent = await app.send_code_request(phone)
        try:
            await app.sign_in(
                phone,
                code=getpass.getpass("Telegram sign-in code: ").strip(),
                phone_code_hash=sent.phone_code_hash,
            )
        except errors.SessionPasswordNeededError:
            await app.sign_in(password=getpass.getpass("Telegram two-step password: "))
        dialogs = [d async for d in app.iter_dialogs() if d.is_group or d.is_channel]
        for i, d in enumerate(dialogs, 1):
            print(f"{i:4}  {d.name}")
        choices = input(
            "University chat numbers, comma-separated (or 'all' for every listed chat): "
        ).strip()
        if choices == "all":
            data["all_groups"] = True
        else:
            indexes = [int(x.strip()) for x in choices.split(",") if x.strip()]
            if not indexes or any(i < 1 or i > len(dialogs) for i in indexes):
                raise Problem("Select at least one listed chat")
            data["chats"] = [dialogs[i - 1].id for i in indexes]
        data["session"] = app.session.save()
        save("telegram", data)
    finally:
        await app.disconnect()


def message_link(entity, message_id):
    username = getattr(entity, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    if getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False):
        return f"https://t.me/c/{entity.id}/{message_id}"
    return ""  # Basic groups have no HTTPS message permalink.


def readable_media(m):
    extras = []
    for field in (
        "poll",
        "web_preview",
        "action",
        "reply_markup",
        "reactions",
        "entities",
        "geo",
        "contact",
        "venue",
    ):
        value = getattr(m, field, None)
        if value:
            values = value if isinstance(value, list) else [value]
            for obj in values:
                if hasattr(obj, "to_dict"):
                    data = obj.to_dict()
                    # Omit document/photo payloads: processed by the file reader.
                    for k in ("photo", "document", "cached_page", "thumb", "thumbs"):
                        data.pop(k, None)
                    extras.append(render(data))
    return "\n".join(extras)


async def media_bytes(app, message):
    import tempfile

    if message.file.size and message.file.size > max_bytes():
        raise Problem("File exceeds CU_FILE_MIB")

    def check_size(current, total):
        if current > max_bytes():
            raise Problem("File exceeds CU_FILE_MIB")

    with tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024) as output:
        result = await app.download_media(
            message, file=output, progress_callback=check_size
        )
        if result is None:
            raise Problem("Telegram media unavailable")
        output.seek(0)
        data = output.read(max_bytes() + 1)
    if len(data) > max_bytes():
        raise Problem("File exceeds CU_FILE_MIB")
    return data


async def store_message(scan, scope, channel, app, m, url, parent=""):
    from ..common import reason

    chat_id = m.chat_id or scope
    key = f"{chat_id}/{m.id}"
    if not known(scan, scope, key):
        sender = m.sender
        author = utils.get_display_name(sender) if sender else str(m.sender_id or "")
        text = m.raw_text or ""
        reply = getattr(m, "reply_to_msg_id", None)
        parent = parent or (f"{chat_id}/{reply}" if reply else "")
        scan.put(
            scope,
            key,
            "reply" if parent else "message",
            text.split("\n")[0][:160] or channel,
            text + "\n" + readable_media(m),
            url,
            channel=channel,
            author=author,
            parent=parent,
            published=m.date,
            state="own" if m.out else "",
        )
    file = m.file
    if file:
        name = file.name or f"{m.id}{file.ext or ''}"
        version = str(getattr(m.document or m.photo, "id", "")) + str(file.size)
        filekey = key + "/file"
        if known(scan, scope, filekey):
            return key
        path = original_path(scan.archive, scan.source, scope, filekey, version)
        if not scan.cached(scope, filekey, version) or not path:
            try:
                data = None if path else await media_bytes(app, m)
                attachment(
                    scan,
                    scope,
                    filekey,
                    version,
                    name,
                    url,
                    lambda: data,
                    channel=channel,
                    parent=key,
                    mime=file.mime_type or "",
                )
            except (OSError, errors.RPCError, Problem, ValueError) as exc:
                detail = reason(exc)
                scan.issue(f"{scope}/file/{filekey}", detail)
                if scan.cached(scope, filekey, version):
                    return key
                scan.put(
                    scope,
                    filekey,
                    "attachment",
                    name,
                    detail,
                    url,
                    channel=channel,
                    parent=key,
                    coverage="unavailable",
                    version=version,
                )
    elif m.media and not readable_media(m):
        scan.put(
            scope,
            key + "/media",
            "attachment",
            type(m.media).__name__,
            "Media type has no decoder",
            url,
            channel=channel,
            parent=key,
            coverage="unparsed",
        )
    return key


async def collect(scan, creds, full):
    app = client(creds)
    await app.connect()
    try:
        if not await app.is_user_authorized():
            raise Problem("Telegram session expired. Run cu-brief connect telegram")
        selected, found = set(creds.get("chats", [])), set()
        async for d in app.iter_dialogs():
            checkpoint()
            if not (
                d.id in selected
                or creds.get("all_groups")
                and (d.is_channel or d.is_group)
            ):
                continue
            found.add(d.id)
            scope = str(d.id)
            with scan.guard(scope):
                previous = scan.problem_count
                cursor = scan.checkpoint(scope, full)
                high = int(cursor or 0)
                # Revisit the latest 100 IDs for edits. Older edits and deletions reconcile weekly.
                async for m in app.iter_messages(d.entity, min_id=max(0, high - 100)):
                    checkpoint()
                    high = max(high, m.id)
                    url = message_link(d.entity, m.id)
                    parent = await store_message(scan, scope, d.name, app, m, url)
                    if (
                        getattr(getattr(m, "replies", None), "comments", False)
                        and m.replies.replies
                    ):
                        async for reply in app.iter_messages(d.entity, reply_to=m.id):
                            checkpoint()
                            await store_message(
                                scan,
                                scope,
                                d.name,
                                app,
                                reply,
                                f"{url}?comment={reply.id}" if url else "",
                                parent,
                            )
                    scan.db.commit()
                if previous == scan.problem_count:
                    scan.complete(scope, high, full=cursor is None)
        for missing in selected - found:
            scan.issue(
                str(missing), "Selected chat is no longer visible to this account"
            )
    finally:
        await app.disconnect()


def sync(scan, creds, full=False):
    asyncio.run(collect(scan, creds, full))
