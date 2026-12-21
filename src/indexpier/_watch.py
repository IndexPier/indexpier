"""One polling writer per MCP session. Readers keep their own native state."""

from contextlib import contextmanager
import logging
from pathlib import Path
import sqlite3
from threading import Event, Thread
from time import monotonic

from ._files import _walk, sync, sync_paths


def _inventory(root, database):
    files = {}
    rules = {}
    for name, path in _walk(root, root, database, fingerprints=rules):
        info = path.lstat()
        files[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    # A rule can change without changing the visible set of files. Notify
    # the writer once per affected directory, even for same-size rewrites.
    for folder, digest in rules.items():
        if digest != rules.get(folder.parent, b""):
            files[(folder / ".gitignore").relative_to(root).as_posix()] = digest
    return files


def _poll(root, database, known, stop, interval, reconcile):
    deadline = monotonic() + reconcile
    while not stop.wait(interval):
        try:
            current = _inventory(root, database)
            if known is None or monotonic() >= deadline:
                sync(root, database, verify=True)
                deadline = monotonic() + reconcile
            elif current != known:
                # Coalesce bursts and include both sides of a rename. Bound
                # the delay even when a producer keeps writing continuously.
                if stop.wait(interval):
                    return
                current = _inventory(root, database)
                changed = {k for k in known.keys() | current.keys()
                           if known.get(k) != current.get(k)}
                if changed:
                    sync_paths(root, database, changed)
            known = current
        except (OSError, ValueError, sqlite3.Error, RuntimeError, KeyError):
            # Never accept a partial inventory as the next deletion baseline.
            if known is not None:
                logging.getLogger(__name__).warning("Refresh failed. Retrying a full folder scan.")
            known = None


@contextmanager
def watch(root, database, *, interval=.25, reconcile=60.):
    root = Path(root).resolve(strict=True)
    database = Path(database).resolve()
    # Inventory first so writes during the initial scan cannot be missed.
    known = _inventory(root, database)
    sync(root, database)
    stop = Event()
    worker = Thread(target=_poll, args=(root, database, known, stop, interval, reconcile),
                    name="indexpier-refresh", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()
