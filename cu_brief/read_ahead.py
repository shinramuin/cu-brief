"""One independent session for the next known read. No archive access on workers."""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager

from .progress import checkpoint, submit_read


@contextmanager
def read_ahead(make_client, *, fetch=None):
    """Overlap one bounded read with foreground work and join before closing.

    The default reads JSON. A custom reader must consume and close its response
    on the worker, including when the caller fails before collecting the result.
    """
    with ExitStack() as cleanup:
        client = worker = pending = None

        def start(path, **params):
            nonlocal client, worker, pending
            checkpoint()
            if client is None:
                client = make_client()
                cleanup.callback(client.http.close)
                worker = cleanup.enter_context(ThreadPoolExecutor(max_workers=1))
            if pending is not None and not pending.done():
                # Foreground work may have failed before consuming the last
                # result. Never queue an unbounded series of speculative reads.
                wait([pending])
            if fetch is None:
                pending = submit_read(worker, client.json, path, **params)
            else:
                pending = submit_read(worker, fetch, client, path, **params)
            return pending

        yield start


def pairs(values, prepare):
    """Prepare every second item while the first runs, retaining input order."""
    remaining = iter(values)
    for first in remaining:
        try:
            second = next(remaining)
        except StopIteration:
            yield first, None
            return
        pending = prepare(second)
        yield first, None
        yield second, pending
