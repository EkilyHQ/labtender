"""On-demand storage accounting. No BLOB reads, cache touches, cleanup or downloads."""

from contextlib import closing
from pathlib import Path
import shutil
import sqlite3


def group(sizes):
    return dict(count=len(sizes), used=sum(sizes.values()))


def local(history, staged):
    with history.lock:
        db = history.connection()
        archived = dict(db.execute("SELECT sha,length(content) FROM slice_files"))
        queue = dict(db.execute("SELECT sha,length(content) FROM queued_uploads"))
    # Count an original once, in decreasing order of durability. Do not add
    # temporary RAM uploads to the disk usage of the application.
    queue = {k: n for k, n in queue.items() if k not in archived}
    pending = {f["sha256"]: f["size"] for f in staged if f["sha256"] not in archived
               and f["sha256"] not in queue}
    return dict(archive=group(archived), queue=group(queue), temporary=group(pending))


def camera(photos):
    path = photos.path
    if not path:
        return None
    try:
        path.stat()
    except FileNotFoundError:
        return dict(count=0, used=0)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        count, used = db.execute("SELECT count(*),coalesce(sum(length(image)),0) FROM samples").fetchone()
        return dict(count=count, used=used)


def replicas(sync):
    if not sync or not sync.initialized:
        return None
    # Objects are stored once across sources and generations. Include retained
    # manifests and incomplete transfers, never multiply a blob by references.
    return dict(used=sync.store.usage(), count=len(sync.store.manifest_paths()),
                files=len(sync.store.index()), limit=sync.store.limit)


def cache(library):
    if not library:
        return None
    with library.cache.connection() as db:
        return library.cache.stats(db) | dict(count=db.execute("SELECT count(*) FROM copies").fetchone()[0])


def disk(home):
    info = shutil.disk_usage(Path(home))
    return dict(total=info.total, free=info.free)


def report(home, history, staged, room, photos):
    result = dict(archive=None, queue=None, temporary=None)
    try:
        result.update(local(history, staged))
    except (OSError, sqlite3.Error):
        pass
    for key, query in (
        ("cache", lambda: cache(getattr(room, "files", None))),
        ("replicas", lambda: replicas(getattr(room, "replication", None))),
        ("photos", lambda: camera(photos)),
        ("disk", lambda: disk(home)),
    ):
        try:
            result[key] = query()
        except (OSError, ValueError, sqlite3.Error):
            result[key] = None
    return result
