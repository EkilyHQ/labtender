"""Signed business data that does not grant authority over a device or service.

Each admitted installation appends to its own chain. The control log alone
defines membership, credentials, queue order, and execution fences. Its
reducer must never consult a receiver's local, possibly incomplete, view.
"""
import copy
import json
import secrets
import time

import studio_members as sm
from studio_plans import BUSINESS, Conflict, ID, SHA, require

FEATURE = b"studio-data-capability/v1"
ROLLOUT = b"studio-protocol-capabilities/v1"
# This profile is part of the signed history. A future envelope must keep
# this validator for v1 decisions even if it no longer emits them.
PROTOCOLS = {"streams": 2, "retire": 1, "recovery": 1}
EVENT = b"studio-data-page/v1"
LIMIT = 410 * 1024
PAGE_COUNT = 128
EMPTY = (0, "", 0)
KINDS = ("catalog", "compute")


def capability(secret, consent):
    return sm.signed(secret, FEATURE, dict(consent=sm.digest(consent), version=1))


def check_capability(who, consent, proof):
    require(isinstance(proof, dict) and proof.get("consent") == sm.digest(consent)
            and type(proof.get("version")) is int and proof["version"] == 1
            and set(proof) == {"consent", "version", "signature"})
    sm.verify(who, FEATURE, proof)


def rollout(secret, consent, membership, index):
    """A separate offer keeps the original all-member certificate replayable."""
    return sm.signed(secret, ROLLOUT, dict(consent=sm.digest(consent), membership=membership,
                                         position=[index.slot, index.head], epoch=index.epoch,
                                         protocols=PROTOCOLS.copy(), version=1))


def supports(proof, features):
    return isinstance(proof.get("protocols"), dict) and all(
        name in PROTOCOLS and type(proof["protocols"].get(name)) is int
        and proof["protocols"][name] == PROTOCOLS[name] for name in features)


def check_rollout(who, consent, proof, membership, *, index=None, features=("streams",)):
    # A joiner can still be at genesis. A voter enabling this protocol must
    # have actually reached the exact pre-transition configuration and head.
    require(isinstance(proof, dict)
            and set(proof) == {"consent", "membership", "position", "epoch", "protocols", "version", "signature"}
            and proof["consent"] == sm.digest(consent) and proof["membership"] == membership
            and type(proof["version"]) is int and proof["version"] == 1
            and supports(proof, features)
            and type(proof["epoch"]) is int and proof["epoch"] >= 0
            and isinstance(proof["position"], list) and len(proof["position"]) == 2
            and type(proof["position"][0]) is int and proof["position"][0] >= 0
            and isinstance(proof["position"][1], str) and SHA.fullmatch(proof["position"][1]))
    if index is not None:
        require(proof["epoch"] == index.epoch and proof["position"] == [index.slot, index.head])
    sm.verify(who, ROLLOUT, proof)


def order(doc):
    return doc["clock"], doc["by"], doc["seq"]


def cursor(doc):
    return doc["seq"], sm.digest(doc), doc["clock"]


def name(who, seq):
    return f"{who}/{seq:020d}"


def validate(index, doc, prior):
    """Per-author sequence and signature survive a forwarding peer/reboot."""
    who = doc["by"]
    require(index.streams and doc["group"] == index.group
            and set(doc) == {"group", "by", "seq", "parent", "clock", "base", "op",
                             "kind", "at", "data", "signature"}
            and type(doc["seq"]) is int and doc["seq"] == prior[0]+1
            and doc["parent"] == prior[1] and doc["kind"] in KINDS
            and type(doc["clock"]) is int and prior[2] < doc["clock"] < 2**63
            and type(doc["base"]) is int and index.streams <= doc["base"] <= index.slot
            and index.witnessed(who, doc["base"])
            and type(doc["at"]) is int and 0 < doc["at"] < 2**53
            and isinstance(doc["data"], dict) and ID.fullmatch(doc["op"])
            and len(sm.canonical(doc)) <= LIMIT)
    sm.verify(who, EVENT, doc)
    data = doc["data"]
    if doc["kind"] == "catalog":
        require(set(data) in ({"changes", "stream", "revision"}, {"changes", "stream", "revision", "coverage"})
                and isinstance(data["changes"], list) and len(data["changes"]) <= 300
                and (data["changes"] or data.get("coverage")) and SHA.fullmatch(data["stream"])
                and type(data["revision"]) is int and data["revision"] >= 0)
        for entry in data["changes"]:
            require(entry["type"] in BUSINESS and SHA.fullmatch(entry["id"])
                    and isinstance(entry["value"], dict) and type(entry["previous"]) is int
                    and entry["previous"] >= 0 and type(entry["deleted"]) is bool
                    and entry.get("restore") is None and not entry.get("resolved"))
    else:
        require(data["action"] in {"create", "start", "assign", "progress", "finish", "failed", "cancel"}
                and ID.fullmatch(data["id"]))


def observation(index, doc, entry):
    """Rebase concurrent sensor observations only. Never revive tombstones."""
    old = index.records.get(entry["id"])
    if not old:
        return entry
    kind = entry["type"]
    if old["type"] != kind or old["deleted"]:
        return
    if kind in ("material", "slot"):
        if entry["deleted"] or entry["observed"] < old["observed"]:
            return
        if kind == "material":
            from materials import combine
            entry = dict(entry, value=combine(old["value"], entry["value"]))
        return dict(entry, previous=old["revision"])
    if old["source"] != doc["by"] or old["revision"] != entry["previous"]:
        return
    return entry


def reduce_page(index, doc, *, strict=False):
    """Use the same copy-on-write reducers for local and replicated work.

    A late progress report, a concurrent assignment or a retired original
    can lose a race. They never invalidate an independent row on the page.
    """
    if doc["kind"] == "compute":
        try:
            return index.calculation(doc)
        except (Conflict, KeyError, ValueError, TypeError, IndexError, AttributeError):
            if strict:
                raise
            return
    data = doc["data"]
    stream = data["stream"]
    before = index.revisions.get(stream, 0)
    require(before == data["revision"])
    owner = index.coverage.get(stream, {}).get("source")
    require(not owner or owner == doc["by"])
    entries = []
    for e in data["changes"]:
        item = observation(index, doc, e)
        if item:
            entries.append(item)
        elif strict:
            require(False)
    def apply(rows, coverage=None):
        page = dict(stream=stream, changes=rows, revision=before)
        if coverage:
            page["coverage"] = coverage
        temp = copy.copy(index)
        temp.revisions = index.revisions | {stream: before}
        temp.catalog(dict(doc, data=page))
        index.records, index.coverage, index.imported = temp.records, temp.coverage, temp.imported
        for row in rows:
            key = row["id"]
            if row["previous"] == 0:
                # Stable, JS-safe IDs independent of arrival order and
                # control slot. Legacy certified row numbers never change.
                index.records[key]["number"] = (1 << 51) + (int(key[:13], 16) >> 1)
                index.records[key]["published"] = [doc["clock"], doc["by"], key]
            elif "published" in old_records[key]:
                index.records[key]["published"] = old_records[key]["published"]
    old_records = index.records
    coverage = data.get("coverage")
    if entries or coverage:
        try:
            apply(entries, coverage)
        except (Conflict, KeyError, ValueError, IndexError, TypeError, AttributeError):
            if strict:
                raise
            for row in entries:
                try:
                    apply([row])
                except (Conflict, KeyError, ValueError, IndexError, TypeError, AttributeError):
                    continue
            if coverage:
                apply([], coverage)
    index.revisions = index.revisions | {stream: before+1}
    return dict(revision=before+1)


def pin(index, docs):
    """Bind a finite dependency prefix to a *control* operation, e.g. removal.

    A fresh install can replay that operation without any external event
    cache. Only signed, contiguous input can advance a checkpoint.
    """
    require(isinstance(docs, list) and 0 < len(docs) <= PAGE_COUNT)
    index.pinned = index.pinned.copy()
    for doc in docs:
        who = doc["by"]
        validate(index, doc, index.pinned.get(who, EMPTY))
        require(doc["base"] < index.slot)
        reduce_page(index, doc)
        index.pinned[who] = cursor(doc)


def sized_page(docs):
    batch, size = [], 0
    for doc in docs:
        if len(batch) >= PAGE_COUNT:
            break
        n = len(sm.canonical(doc)) + 1
        if batch and n + size > LIMIT:
            break
        batch.append(doc)
        size += n
    return batch, size


def page(docs):
    return sized_page(docs)[0]


class Streams:
    """The journal exposes a certified index and this local read projection."""
    def __init__(self, journal):
        self.journal = journal
        self.base = self.view = journal.state
        self.rows = {}
        self.heads = self.base.pinned.copy()
        self.clock = max((v[2] for v in self.heads.values()), default=0)
        for ident, doc in journal.vault.items("events"):
            who = doc["by"]
            require(ident == name(who, doc["seq"]))
            if doc["seq"] <= self.base.pinned.get(who, EMPTY)[0]:
                continue
            validate(self.base, doc, self.heads.get(who, EMPTY))
            self.heads[who] = cursor(doc)
            self.clock = max(self.clock, doc["clock"])
            self.rows[who, doc["seq"]] = doc
        self.sorted = sorted(self.rows.values(), key=order)
        if self.base.streams:
            # A missing final row must not let an author reuse its sequence.
            require(journal.vault.get("system", "event-heads") == sm.digest(self.heads))
        if self.sorted:
            self.rebuild()

    def seal_checkpoint(self, after, pages):
        """Called inside the same transaction that records the decision."""
        self.project()
        heads = self.heads.copy()
        for doc in pages:
            key = doc["by"], doc["seq"]
            require(self.rows.get(key, doc) == doc)
            self.journal.vault.drop("events", name(*key))
        for who, pos in after.pinned.items():
            if heads.get(who, EMPTY)[0] < pos[0]:
                heads[who] = pos
        self.journal.vault.put("system", "event-heads", sm.digest(heads))
        # Only an exact prefix of the already projected order can be reused.
        # Legacy borrowed imports record a control slot and must be replayed.
        if pages and self.sorted[:len(pages)] == pages and self.base.imported == self.view.imported:
            return len(pages)
        return 0

    def rebuild(self):
        view = copy.copy(self.base)
        for doc in self.sorted:
            reduce_page(view, doc)
        # Keep the identity of unchanged attempts for workers doing I/O.
        view.compute = {k: self.view.compute[k] if self.view.compute.get(k) == v else v
                        for k, v in view.compute.items()}
        self.view = view

    def project(self, *, sealed=0):
        new = self.journal.state
        if self.base is new:
            return self.view
        old, self.base = self.base, new
        if new.pinned is not old.pinned:
            for who, head in new.pinned.items():
                if head[0] >= self.heads.get(who, EMPTY)[0]:
                    self.heads[who] = head
                self.clock = max(self.clock, head[2])
            if sealed:
                # learn() supplies this count only after the SQLite commit.
                for d in self.sorted[:sealed]:
                    del self.rows[d["by"], d["seq"]]
                self.sorted = self.sorted[sealed:]
            else:
                self.rows = {k: d for k, d in self.rows.items() if k[1] > new.pinned.get(k[0], EMPTY)[0]}
                self.sorted = sorted(self.rows.values(), key=order)
        if not self.sorted:
            self.view = new
        elif not sealed and any(getattr(new, k) is not getattr(old, k) for k in (
                "records", "directory", "compute", "devices", "pinned", "banned", "joined")):
            self.rebuild()
        else:
            view = copy.copy(new)
            for k in ("records", "compute", "coverage", "revisions", "imported"):
                setattr(view, k, getattr(self.view, k))
            self.view = view
        return self.view

    def frontier(self):
        self.project()
        return {who: pos[0] for who, pos in self.heads.items()}

    def digest(self):
        """Identity of both the certified log and every business-data prefix."""
        self.project()
        if not self.heads:
            return self.base.head
        return sm.digest([self.base.head, self.heads])

    def missing(self, seen):
        self.project()
        require(isinstance(seen, dict) and len(seen) <= 256
                and all(type(n) is int and n >= 0 for n in seen.values()))
        return page(d for d in self.sorted if d["seq"] > seen.get(d["by"], 0))

    def append(self, kind, data, op):
        self.project()
        who = self.journal.me
        last = self.heads.get(who, EMPTY)
        doc = sm.signed(self.journal.secret, EVENT, dict(group=self.base.group, by=who,
            seq=last[0]+1, parent=last[1], clock=self.clock+1, base=self.base.slot, kind=kind,
            op=op or secrets.token_hex(16), at=int(time.time()), data=json.loads(sm.canonical(data))))
        return doc, self.ingest([doc], local=True)

    def ingest(self, docs, *, local=False, witness=None):
        self.project()
        require(isinstance(docs, list) and 0 < len(docs) <= PAGE_COUNT)
        active = self.base.active(self.journal.log)
        if witness is not None:
            # Only a fresh authenticated pull from a surviving member may
            # relay a retired author's previously accepted data. Direct
            # pushes and new writes require current authorization.
            require(not local and witness in active)
        heads, added = self.heads.copy(), []
        for d in docs:
            who, seq = d["by"], d["seq"]
            require(who in active or (witness is not None and who in self.base.banned))
            if seq <= heads.get(who, EMPTY)[0]:
                require(not local and self.rows.get((who, seq), d) == d)
                continue
            validate(self.base, d, heads.get(who, EMPTY))
            heads[who] = cursor(d)
            added.append(d)
        if not added:
            return
        previous, ordered = self.view, self.sorted
        try:
            if ((not ordered or order(ordered[-1]) < order(added[0]))
                    and sorted(added, key=order) == added):
                self.view = copy.copy(previous)
                for d in added:
                    result = reduce_page(self.view, d, strict=local)
                self.sorted = ordered + added
            else:
                require(not local)
                self.sorted = sorted(ordered + added, key=order)
                self.rebuild()
                result = None
            vault = self.journal.vault
            with vault.decision() if local else vault.atomic():
                for d in added:
                    vault.put("events", name(d["by"], d["seq"]), d)
                vault.put("system", "event-heads", sm.digest(heads))
        except BaseException:
            self.view, self.sorted = previous, ordered
            raise
        self.heads = heads
        for d in added:
            self.rows[d["by"], d["seq"]] = d
            self.clock = max(self.clock, d["clock"])
        if self.journal.on_commit:
            for kind in {d["kind"] for d in added}:
                self.journal.on_commit(dict(kind=kind, data={}))
        return result
