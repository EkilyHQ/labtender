"""Rebuild only the business objects identified by this group's signed journal.

The materialized index is replayable. A verified legacy file or image can
repair a missing object, but a cache hit can never create a record, undo a
deletion, admit a member, or establish a device or execution identity.
"""
import asyncio
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing

import studio_chat
import studio_members as sm
import studio_queue_view
from studio_plans import require


def eligible(c, who, pk, link):
    return bool(c.ready() and who in c.state.active(c.log) and c.peer(who) == pk
                and link and c.room.links.get(pk) is link and c.room.can_snapshot(pk)
                and link.get("group") == c.log.group
                and link["node"] == c.log.cards[who]["node"] and link["key"] == c.log.cards[who]["key"])


def original(store, cache, source, pk, ref, samples, file):
    """Check the paired installation and its current tombstones before reading."""
    sha = ref["sha"]
    if store and store.authorized and store.authorized(source):
        if file:
            for library in (store.library, store.held_uploads):
                rows = library.get(source, ())
                if any(row["sha256"] == sha and not row.get("hidden") and row["size"] == ref["size"]
                       for row in rows):
                    return store.read({"sizes": {sha: ref["size"]}}, sha)
        if samples and (spec := store.datasets.get(source)):
            data = store.offline(source)
            if data and any(i["id"] in samples and i["sha256"] == sha and i["shared"]
                            for i in data["items"]):
                return store.read(spec, sha)
    if file and cache and (hit := cache.get(sha, 1, "download", touch=False)):
        meta, raw = hit
        pairing = meta.get("pairing")
        if pairing and pairing[0] == pk and cache.authorized and cache.authorized(pairing):
            return raw


async def repair(c, ref):
    from replication import identity
    store = getattr(getattr(c.room, "replication", None), "store", None)
    cache = getattr(getattr(c.room, "files", None), "cache", None)
    if not (store or cache):
        return False
    sha = ref["sha"]
    channel, epoch = c.channel, c.state.epoch
    owners = {}
    for row in c.state.records.values():
        if (row["scope"] != "studio" or ref not in row["files"] or not c.content.visible(row)
                or row["type"] not in ("sample", "file", "attachment", "directory")):
            continue
        if row["type"] == "directory" and "queue" not in row["value"]:
            continue
        source = owners.setdefault(row["source"], dict(samples=set(), file=False))
        if row["type"] == "sample":
            source["samples"].add(row["value"]["id"])
        elif sha not in c.state.directory.retired:
            source["file"] = True
    for who, flags in owners.items():
        pk = c.peer(who)
        link = c.room.links.get(pk)
        if not eligible(c, who, pk, link):
            continue
        try:
            raw = await asyncio.to_thread(original, store, cache, identity(link), pk, ref, **flags)
        except (OSError, ValueError, TypeError, LookupError, sqlite3.Error):
            continue
        if not raw or len(raw) != ref["size"] or hashlib.sha256(raw).hexdigest() != sha:
            continue
        require(c.channel is channel and c.state.epoch == epoch and eligible(c, who, pk, link)
                and c.content.entries().get(sha) == ref)
        require(await c.content.save(raw) == ref)
        return True
    return False


def report(c):
    """Local management only. Exact IDs and digests, no credentials or file contents."""
    state = c.state
    catalog = c.catalog
    rows = [r for r in state.records.values() if r["scope"] == "studio"]
    visible = [r for r in rows if c.content.visible(r)]
    objects = c.content.manifest()
    queues = catalog.queued_views()
    def profile(key):
        plan = state.plans.get(key, {})
        legacy = queues.get(key, {})
        ids = [r["taskId"] for r in (plan.get("items", []) if plan.get("migrated") else legacy.get("items", []))]
        survey, problems = Counter(), []
        if not plan.get("migrated"):
            for who in sorted(state.legacy_actors.get(key, set()) | set(c.log.active)):
                node = c.log.cards[who]["node"]
                row = studio_queue_view.inventory_record(state, who, key)
                if not row:
                    reason = "lost" if who in state.banned else "unknown"
                    survey[reason] += 1
                    problems.append(dict(node=node, kind=reason))
                    continue
                value = row["value"]
                issues = studio_queue_view.issues(state, who, key, value)
                if who in state.banned and studio_queue_view.freeze_conflict(
                        state, key, who, c.vault.get("queue-freeze", key + "/" + who)):
                    issues.append(dict(kind="freeze-conflict"))
                queue = value.get("queue", {})
                for issue in issues:
                    problems.append(dict(node=node, **{k: issue[k] for k in (
                        "kind", "attempt", "id", "entry", "record", "sha") if k in issue}))
                if issues:
                    survey["incomplete" if any(i["kind"] == "incomplete" for i in issues) else "review"] += 1
                elif queue.get("items"):
                    survey["nonempty"] += 1
                else:
                    survey["empty" if value["device"] else "unconfigured"] += 1
                for item in queue.get("items", []):
                    sha = value["originals"].get(str(item["id"]), {}).get("sha")
                    if not sha or sha in state.directory.retired or sha not in c.content.checked:
                        uid = sm.digest([state.group, who, queue["generation"], key, value["device"], item["id"]])
                        problems.append(dict(node=node, kind="unbound" if not sha else
                                             "removed" if sha in state.directory.retired else "unverified",
                                             taskId=uid, entry=item["id"], sha=sha))
        return dict(physical=key, taskIds=ids, migrated=bool(plan.get("migrated")), revision=plan.get("revision"),
                    legacy=dict(survey), legacyIssues=problems, pending=bool(plan.get("active") or problems),
                    needsOrder=bool(legacy.get("needsOrder")),
                    rotation=state.devices[key]["rotate"], partialHistory=catalog.partial(key))

    coverage = [dict(node=c.log.cards[page["source"]]["node"], generation=page["generation"],
                     complete=page["complete"], inventory=page.get("inventory", False),
                     directory=(page["source"], page["generation"]) in state.directory.seeds)
                for page in state.coverage.values()]
    missing = [dict(type=r["type"], digest=r["digest"]) for r in objects if not r["available"]]
    gaps = [dict(type=kind, digest=sha) for sha, kind in catalog.gaps.items() if sha not in c.content.checked]
    # Compare business identities and content independently of log head.
    # A telemetry update need not invalidate an otherwise complete copy.
    fingerprints = dict(
        history=sm.digest(sorted(v["id"] for v in catalog.events())),
        directory=sm.digest([state.directory.view(), state.directory.retired]),
        files=sm.digest(sorted(c.content.entries().keys())),
        entities=sm.digest(sorted((v["type"], v["id"]) for v in visible)),
        tasks=sm.digest(sorted((key, value["status"]) for key, value in state.tasks.items())),
    )
    ledgers = {}
    for name in ("prices", "weights"):
        book = getattr(c.room, name, None)
        if book is not None:
            ledgers[name] = dict(rows=len(book.rows), digest=book.version)
            if name == "prices":
                ledgers[name]["purchases"] = sum(len(row) == 4 for row in book.rows.values())
    if getattr(c.room, "branding", None):
        ledgers["branding"] = dict(digest=sm.digest(c.room.branding.version()))
    return dict(schema=2, revision=state.slot, head=state.head, fingerprints=fingerprints, ledgers=ledgers,
                admitted=len(state.active(c.log)), awaitingConsent=len(set(c.log.active) - set(state.joined)),
                coverage=coverage, imported=dict(Counter(state.records[k]["type"] for k in state.imported)),
                counts=dict(Counter(r["type"] for r in visible)), history=len(catalog.events()),
                review=sum(bool(r.get("review") or r["value"]["status"] == "review") for r in catalog.events()),
                devices=[profile(k) for k in sorted(state.devices)], tasks=len(state.tasks),
                attempts=dict(Counter(t["state"] for t in state.attempts.values())),
                work=dict(Counter(t["status"] for t in state.compute.values() if c.content.visible(t))),
                files=len(catalog.files()), folders=len(state.directory.folders), trash=len(state.directory.trash),
                deleted=len(state.directory.retired), tombstones=sum(bool(r["deleted"]) for r in rows),
                listed=len(objects), recovered=sum(r["recovered"] for r in objects),
                protected=sum(r["protected"] for r in objects), missing=missing, sourceGaps=gaps,
                digest=sm.digest(sorted((r["id"], r["revision"], r["source"], r["deleted"]) for r in rows)))


def message_summary(path, log):
    """Verify the original signed messages, including embedded pictures and cards."""
    summary = hashlib.sha256()
    counts = dict(messages=0, pictures=0, cards=0)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
            for author, nonce, channel, body in db.execute(
                    "SELECT author,nonce,channel,doc FROM messages ORDER BY author,nonce"):
                row = json.loads(body)
                studio_chat.valid(row, log, archived=True)
                sm.require((author, nonce, channel) == (row["author"], row["nonce"], row["channel"]))
                summary.update(hashlib.sha256(sm.canonical(row)).digest())
                counts["messages"] += 1
                counts["pictures"] += bool(row["image"])
                counts["cards"] += bool(row["card"])
    except studio_chat.INVALID:
        return dict(verified=False)
    return dict(verified=True, digest=summary.hexdigest(), **counts)


async def inventory(c):
    channel, log, board = c.channel, c.log, c.room.chat
    result = dict(verified=False)
    if board.active() and board.group == log.group:
        result = await asyncio.to_thread(message_summary, board.path, log)
    if not c.ready() or c.channel is not channel or c.log is not log:
        from fastapi import HTTPException
        raise HTTPException(403)
    return dict(report(c), chat=result)
