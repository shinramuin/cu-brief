"""Read and validate Time pages and discussions before archive reconciliation."""

from collections import Counter

from ..common import Problem
from ..progress import checkpoint
from ..read_ahead import pairs

ROOT = "/api/v4"
PAGE = 200
# Time sends epoch milliseconds. datetime cannot render year 10000.
TIMESTAMP_LIMIT = 253_402_300_800_000


def channel_page(get, cid, cursor, before=""):
    """Build the same request for a foreground or read-ahead client."""
    if not cursor:
        params = {"per_page": PAGE, "collapsedThreads": "false"}
        if before:
            params["before"] = before
        return get(f"{ROOT}/channels/{cid}/posts", **params)
    return get(
        f"{ROOT}/channels/{cid}/posts",
        since=max(1, int(cursor) - 1000),
        collapsedThreads="false",
    )


def _valid_files(post):
    # Omitted and null arrays are both normal on posts without attachments.
    # A string is iterable too, but its characters are not file identifiers.
    ids = post.get("file_ids")
    if ids is not None and (
        not isinstance(ids, list)
        or any(not isinstance(fid, str) or not fid for fid in ids)
    ):
        return False
    metadata = post.get("metadata")
    if metadata is None:
        return True
    if not isinstance(metadata, dict):
        return False
    files = metadata.get("files")
    return files is None or (
        isinstance(files, list)
        and all(
            isinstance(info, dict) and isinstance(info.get("id"), str) and info["id"]
            for info in files
        )
    )


def valid_post(pid, post, cid):
    """Never use a foreign row or a malformed deletion flag to reconcile history."""
    return (
        isinstance(pid, str)
        and bool(pid)
        and isinstance(post, dict)
        and post.get("id", pid) == pid
        and post.get("channel_id", cid) == cid
        and isinstance(post.get("message", ""), str)
        and (post.get("root_id") is None or isinstance(post["root_id"], str))
        and type(post.get("create_at", 0)) is int
        and 0 <= post.get("create_at", 0) < TIMESTAMP_LIMIT
        and type(post.get("delete_at", 0)) is int
        and post.get("delete_at", 0) >= 0
        and type(post.get("reply_count", 0)) is int
        and post.get("reply_count", 0) >= 0
        and _valid_files(post)
    )


def valid_order(batch, posts):
    """Deltas and threads can omit order or include extra posts by reference."""
    if "order" not in batch:
        return True
    order = batch["order"]
    return (
        isinstance(order, list)
        and len(order) <= len(posts)
        and all(isinstance(pid, str) and pid in posts for pid in order)
        and len(set(order)) == len(order)
    )


def _page_posts(batch, cid):
    posts = batch.get("posts") if isinstance(batch, dict) else None
    if (
        not isinstance(posts, dict)
        or not valid_order(batch, posts)
        or any(not valid_post(pid, post, cid) for pid, post in posts.items())
    ):
        raise Problem("Unexpected Time post list")
    return posts


def history(api, cid, cursor, *, new_only=False, pending=None):
    if cursor:
        batch = (
            pending.result()
            if pending is not None
            else channel_page(api.json, cid, cursor)
        )
        # A capped delta is followed by a separate request for the head.
        pending = None
        posts = _page_posts(batch, cid)
        # A saturated 'since' response has no continuation token. Reconcile from the head.
        if (
            len(posts) < 1000
            and not batch.get("has_next")
            and not batch.get("next_post_id")
        ):
            yield posts, False
            return
        if new_only:
            # Include updated threads from the capped response, then page across
            # the creation-time boundary to catch all new posts.
            yield posts, False
    before, visited = "", set()
    while True:
        batch = (
            pending.result()
            if pending is not None
            else channel_page(api.json, cid, None, before)
        )
        pending = None
        posts = _page_posts(batch, cid)
        order = batch.get("order")
        if order is None or (
            not order and (posts or batch.get("has_next") or batch.get("prev_post_id"))
        ):
            raise Problem("Unexpected Time post list")
        if order and order[-1] in visited:
            raise Problem("Time history cursor repeated")
        yield posts, not (new_only and cursor)
        if not order:
            break
        if (
            new_only
            and cursor
            and 0 < posts[order[-1]].get("create_at", 0) < int(cursor) - 1000
        ):
            break
        before = order[-1]
        visited.add(before)


def _missing_threads(cid, batch, roots):
    # With collapsedThreads=false a page often already contains every reply.
    # Only count distinct, live posts verified against their channel and key.
    counts = Counter(
        p["root_id"]
        for key, p in batch.items()
        if p.get("root_id")
        and p.get("id") == key
        and p.get("channel_id") == cid
        and not p.get("delete_at")
    )
    missing = {}
    for pid, p in batch.items():
        expected = p.get("reply_count")
        if not expected or p.get("root_id") or pid in roots:
            continue
        if (
            p.get("id") == pid
            and p.get("channel_id") == cid
            and counts[pid] == expected
        ):
            roots.add(pid)
            continue
        missing[pid] = expected
    return missing


def with_replies(scan, api, cid, batch, roots, prepare=None):
    """Expand only unresolved roots. Validate and merge on the archive thread."""
    missing = _missing_threads(cid, batch, roots)
    if not missing:
        return batch

    def request(get, pid):
        return get(f"{ROOT}/posts/{pid}/thread", collapsedThreads="false")

    # The channel page has arrived. Reuse the second history connection for
    # a pair of discussions, then release it for distinct author lookups.
    reads = (
        pairs(missing, lambda pid: request(prepare, pid))
        if prepare
        else ((pid, None) for pid in missing)
    )
    posts = dict(batch)
    for pid, pending in reads:
        checkpoint()
        with scan.guard(cid + "/thread/" + pid):
            thread = pending.result() if pending is not None else request(api.json, pid)
            replies = thread.get("posts") if isinstance(thread, dict) else None
            if (
                not isinstance(replies, dict)
                or not valid_order(thread, replies)
                or any(
                    not valid_post(key, reply, cid)
                    or (reply.get("root_id") or key) != pid
                    for key, reply in replies.items()
                )
            ):
                raise Problem("Unexpected Time thread")
            posts.update(replies)
            # A count from the thread itself can reflect deletions since
            # the history response. Never use a missing count as proof of zero.
            wanted = replies.get(pid, {}).get("reply_count", missing[pid])
            received = sum(
                key != pid and not reply.get("delete_at")
                for key, reply in replies.items()
            )
            if (
                thread.get("has_next")
                or thread.get("next_post_id")
                or received < wanted
            ):
                # Keep the actual posts, but protect earlier rows and the cursor.
                raise Problem("Time returned an incomplete thread")
            roots.add(pid)
    return posts
