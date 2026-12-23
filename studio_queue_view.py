"""One read model per physical printer, including before the first certified plan.

The per-endpoint observations never travel back out in a forwarded overview.
A view of unrelated old revisions has NO revision suitable for a mutation.
"""
import hashlib
import json
import re

HEX = re.compile(r"[a-f0-9]{64}")
GEN = re.compile(r"[a-f0-9]{32}")
MAX_ID = (1 << 53) - 1


def number(value, minimum=1):
    return type(value) is int and minimum <= value <= MAX_ID


def clean_queue(q):
    """An entire validated observation or nothing. Never restore an operation token."""
    if (not isinstance(q, dict) or not number(q.get("revision"), 0)
            or not isinstance(q.get("items"), list) or len(q["items"]) > 100):
        return
    out = dict(revision=q["revision"], items=[])
    for field, rule in (("planId", HEX), ("generation", GEN)):
        if field in q:
            if not isinstance(q[field], str) or not rule.fullmatch(q[field]):
                return
            out[field] = q[field]
    if q.get("frozen") is True:
        out["frozen"] = True
    seen = set()
    for row in q["items"]:
        if (not isinstance(row, dict) or not number(row.get("id")) or row["id"] in seen
                or not isinstance(row.get("task"), str) or len(row["task"]) > 1024
                or not number(row.get("plate")) or row.get("record") is not None and not number(row["record"])
                or "review" in row and type(row["review"]) is not bool):
            return
        seen.add(row["id"])
        seconds = row.get("seconds")
        item = dict(id=row["id"], task=row["task"], plate=row["plate"], record=row.get("record"),
                    seconds=seconds if type(seconds) in (float, int) and 0 < seconds <= MAX_ID else None)
        if row.get("review"):
            item["review"] = True
        if "planId" in out:
            if not isinstance(row.get("taskId"), str) or not HEX.fullmatch(row["taskId"]):
                return
            item["taskId"] = row["taskId"]
        out["items"].append(item)
    return out


def retain(row, old, stamp):
    """Called inside the authenticated per-installation cache scope only."""
    if row.get("kind") != "3d":
        return {}
    current = None if row.get("queueError") else clean_queue(row.get("printQueue"))
    previous = old.get("queueSnapshot") if old and old.get("physical") == row.get("physical") else None
    if previous:
        prior = previous["queue"]
        if current and prior.get("planId") and "planId" not in current:
            # A restart or restored old database cannot undo a certified cutover.
            current = None
        if (current and prior.get("planId") == current.get("planId")
                and prior.get("generation") == current.get("generation")
                and (current["revision"] < prior["revision"] or
                     current["revision"] == prior["revision"] and current["items"] != prior["items"])):
            current = None
        if current is None:
            return dict(queueSnapshot=previous)
    if current is not None:
        return dict(queueSnapshot=dict(queue=current, at=stamp))
    return {}


def observation(row, cached):
    """Only this collector may attach a stale source. Never trust a peer-supplied URL."""
    row.pop("queueSnapshot", None)
    if row.get("kind") != "3d" or not cached or row.get("physical") != cached.get("physical"):
        return
    saved = cached.get("queueSnapshot")
    if saved and (row.get("meshOnline") is False or row.get("queueError")
                  or clean_queue(row.get("printQueue")) != saved["queue"]):
        row["queueSnapshot"] = saved


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def view_id(uid):
    # Strictly negative, exactly representable in JavaScript and never a
    # valid entry for the legacy or certified mutation endpoints.
    return -1 - int(uid[:13], 16)


def origin(row, local):
    if row.get("meshNode"):
        return row["meshNode"], row["id"].partition(":")[2]
    return local, row["id"]


def _merge(group, local, task_key, evidence):
    # A locally verified plan supersedes ALL old observations, including
    # stale task IDs, old hosts returning from backup and pending receipts.
    if any(d.get("studioPlan") for d in group):
        for d in group:
            d.pop("queueSnapshot", None)
            d.pop("queueError", None)
        return
    # The signed directory persists each local queue independently of any
    # active route. Never append these virtual observations to the device list.
    sources = {}
    incomplete = False
    readings = list(group)
    for (node, device), entry in evidence.items():
        saved = entry["queue"]
        readings.append(dict(id=device if node == local else "@" + node + ":" + device,
                             meshNode=node if node != local else None,
                             studioPhysical=group[0]["studioPhysical"], entityId=group[0]["entityId"],
                             queueSnapshot=dict(queue=saved, at=entry["at"])))
    for row in sorted(readings, key=lambda r: origin(r, local)):
        saved = row.pop("queueSnapshot", None)
        q = saved["queue"] if saved else None if row.get("queueError") else clean_queue(row.get("printQueue"))
        node, device = origin(row, local)
        indexed = evidence.get((node, device))
        if not q:
            if not indexed and (row.get("queueError") or row.get("printQueue") is not None or row.get("meshOnline") is False):
                incomplete = True
            continue
        if not saved and row.get("meshOnline") is False:
            incomplete = True
            continue
        # Relays of one committed plan, and different observations of the
        # same source, do not create additional print intentions.
        if indexed and "generation" not in q and "planId" not in q:
            baseline = indexed["queue"]
            if q["revision"] == baseline["revision"] and q["items"] == baseline["items"]:
                q = baseline
        identity = ("plan", q["planId"]) if "planId" in q else ("source", node, device)
        prior = sources.get(identity)
        if prior:
            old, _, was_saved = prior
            if old.get("generation") and q.get("generation") and old["generation"] != q["generation"]:
                # Generation counters are not comparable across databases.
                # Never resolve an old entry against a replacement database.
                incomplete = True
                if not was_saved or saved and was_saved["at"] >= saved["at"]:
                    continue
            elif q["revision"] == old["revision"]:
                if q["items"] != old["items"]:
                    incomplete = True
                if not was_saved or saved:
                    continue
            elif q["revision"] < old["revision"]:
                continue
        sources[identity] = q, row, saved

    if not sources:
        if incomplete:
            for row in group:
                row["queueError"] = True
                row.pop("printQueue", None)
        return

    stale = [s["at"] for q, _, s in sources.values() if s and q["items"]]
    occupied = [key for key, (q, _, _) in sources.items() if q["items"]]
    # Until cutover, choose a live sole queue holder over a different
    # installation's empty queue. It remains a legacy route, not a lease.
    bound = any(d.get("studioPhysical") for d in group)
    if not bound and len(occupied) == 1:
        q, owner, saved = sources[occupied[0]]
        if not saved and owner.get("online") and owner.get("meshOnline") is not False and owner.get("canReprint"):
            for d in group:
                if d is owner:
                    d.pop("alternateOf", None)
                else:
                    d["alternateOf"] = owner["id"]

    # No transient view may be posted as a native queue revision. Only a
    # single available legacy owner can use its own native revision.
    if (not bound and not stale and not incomplete and len(occupied) <= 1
            and not any(q.get("frozen") or "planId" in q for q, _, _ in sources.values())):
        main = next((d for d in group if not d.get("alternateOf")), None)
        if main and (not occupied or sources[occupied[0]][1] is main):
            primary = clean_queue(main.get("printQueue"))
            if primary:
                main["printQueue"] = primary
                for d in group:
                    if d is not main:
                        d["printQueue"] = dict(primary, readOnly=True, owner=main["id"])
                return

    items = []
    for identity in sorted(sources):
        q, row, saved = sources[identity]
        directory = evidence.get(origin(row, local))
        for item in q["items"]:
            uid = (item.get("taskId") or (task_key and task_key(row, origin(row, local), q, item))
                   or digest([row.get("entityId"), identity, item["id"]]))
            # Negative view IDs cannot hit native or certified operations.
            out = dict(item, id=view_id(uid), taskId=uid,
                       sourceDevice=row["id"], sourceEntry=item["id"])
            if directory and directory["queue"] == q and uid in directory["assets"]:
                out["studioAsset"] = True
            items.append(out)
    view = dict(items=items, revision=-1, readOnly=True, provisional=True,
                needsOrder=len(occupied) > 1, incomplete=incomplete)
    if stale:
        view["snapshotAt"] = min(stale)
    for d in group:
        d.pop("queueError", None)
        d["printQueue"] = view


def project(rows, local, *, task_key=None, evidence=None):
    """Apply once after route validation and certified catalog projection."""
    groups = {}
    for row in rows:
        if row.get("kind") == "3d":
            groups.setdefault(row.get("entityId") or row["id"], []).append(row)
    for group in groups.values():
        _merge(group, local, task_key, (evidence or {}).get(group[0].get("studioPhysical"), {}))
    return rows


def index_queues(center, scan, add):
    """Persist the workspace's read-only queue directory until cutover.

    A directory record is not a freeze receipt and cannot be used for dispatch.
    The catalog's source check and encrypted, resumable content store apply
    to these file references just as to other scoped records.
    """
    import studio_members as sm

    files = {(u["device"], u["entry"]): (item, u)
             for item in scan["files"] for u in item["uses"] if u["kind"] == "queue"}
    configured = center.devices.configured()
    mapped = {d["id"] for d in configured.values()}
    unresolved = any(device not in mapped and (q["items"] or scan.get("pending", {}).get(device))
                     for device, q in scan.get("queues", {}).items())
    for key, desc in center.state.devices.items():
        if desc["kind"] != "3d" or center.state.plans.get(key, {}).get("migrated"):
            continue
        uid = sm.digest([center.log.group, "queue-directory", center.me, key])
        prior = center.state.records.get(uid)
        device = configured.get(key, {}).get("id", "")
        raw = scan.get("queues", {}).get(device)
        pending = scan.get("pending", {}).get(device)
        if not device:
            # Only a completed read of an installation with no unmapped
            # jobs can certify the absence of a local queue. Losing a device
            # configuration never erases an earlier signed observation.
            if (unresolved or "queues" not in scan or center.me in desc.get("aliases", {})
                    or prior and prior["value"]["device"]):
                continue
            raw = dict(generation=scan["generation"], revision=0, items=[])
            pending = []
        q = clean_queue(raw)
        if pending:
            # Telemetry time is already recorded in history. It must not
            # cause a fresh catalog decision on every printer heartbeat.
            pending = [{k: v for k, v in item.items() if k != "seen"} for item in pending]
        if not q:
            continue
        old = prior and prior["value"].get("queue")
        if old and (q["generation"] != old["generation"] or prior["value"]["device"] != device):
            if old["items"] or prior["value"].get("pending") or prior["value"].get("dispatching"):
                continue
        if old and old["generation"] == q["generation"] and (q["revision"] < old["revision"] or
                q["revision"] == old["revision"] and q != old):
            continue
        originals, refs = {}, {}
        for row in raw["items"]:
            pair = files.get((device, row["id"]))
            if not pair:
                continue
            item, use = pair
            sha = item["sha256"]
            if (sha != row["sha256"] or use["plate"] != row["plate"] or sha in center.state.directory.retired
                    or not valid_filename(use["filename"])):
                continue
            refs[sha] = dict(sha=sha, size=item["size"])
            originals[str(row["id"])] = dict(sha=sha, filename=use["filename"])
        if old and old["generation"] == q["generation"] and prior["value"]["device"] == device:
            # A disappearing legacy upload is not an edit. Keep the proven
            # binding so repair can still use a surviving encrypted copy.
            surviving = {str(item["id"]) for item in q["items"]}
            known = {r["sha"]: r for r in prior["files"]}
            for entry, asset in prior["value"]["originals"].items():
                sha = asset["sha"]
                if entry not in surviving or sha in center.state.directory.retired:
                    continue
                if entry in originals and originals[entry]["sha"] != sha:
                    pending = [*(pending or []), dict(kind="review", entry=int(entry))]
                originals[entry] = asset
                refs[sha] = known[sha]
            used = {asset["sha"] for asset in originals.values()}
            refs = {sha: ref for sha, ref in refs.items() if sha in used}
        add("directory", uid, dict(physical=key, device=device, queue=q, originals=originals,
                                   pending=pending, dispatching=bool(center.reprints.dispatching)),
            files=refs.values())


def valid_filename(name):
    return isinstance(name, str) and 0 < len(name) <= 512 and not any(ch in name for ch in ("/", "\\", "\0"))


def validate_directory(index, who, entry, old):
    """Check source, order and original bindings before a voter accepts the page."""
    import studio_members as sm
    from studio_plans import require

    value = entry["value"]
    if "queueHolders" in value:
        holders = value["queueHolders"]
        require(entry["id"] == sm.digest([index.group, "holds", who, value["generation"]])
                and GEN.fullmatch(value["generation"]) and (not old or who == old["source"])
                and isinstance(holders, dict) and isinstance(value["holds"], dict))
        for sha, counts in holders.items():
            require(HEX.fullmatch(sha) and isinstance(counts, dict)
                    and all(HEX.fullmatch(k) and number(n) for k, n in counts.items())
                    and sum(counts.values()) <= value["holds"][sha]["queue"])
    if "queue" not in value:
        require(not old or "queue" not in old["value"])
        return
    key = value["physical"]
    q = clean_queue(value["queue"])
    refs = {r["sha"] for r in entry["files"]}
    require(entry["id"] == sm.digest([index.group, "queue-directory", who, key])
            and entry["scope"] == "studio" and not entry["deleted"] and key in index.devices
            and index.devices[key]["kind"] == "3d"
            and q and q == value["queue"] and "generation" in q and "planId" not in q
            and (re.fullmatch("[A-Za-z0-9_-]{1,96}", value["device"])
                 or value["device"] == "" and not q["items"] and not q["revision"] and not value["pending"])
            and isinstance(value["originals"], dict) and type(value["dispatching"]) is bool
            and (value["pending"] is None or isinstance(value["pending"], list))
            and all(item["id"] <= q["revision"] for item in q["items"])
            and set(value["originals"]) <= {str(row["id"]) for row in q["items"]}
            and all(valid_filename(item["filename"]) for item in value["originals"].values())
            and len(refs) == len(entry["files"]) and refs == {item["sha"] for item in value["originals"].values()}
            and not refs.intersection(index.directory.retired))
    if old:
        before = old["value"]["queue"]
        same = before["generation"] == q["generation"] and old["value"]["device"] == value["device"]
        require(who == old["source"] and
                ((q["revision"] > before["revision"] or q == before) if same else
                 not (before["items"] or old["value"].get("pending") or old["value"].get("dispatching"))))
        if same:
            previous = old["value"]["originals"]
            for item in q["items"]:
                uid = str(item["id"])
                if uid in previous and previous[uid]["sha"] not in index.directory.retired:
                    require(value["originals"].get(uid) == previous[uid])


def directory(center, records):
    """Resolve signed historical observations. No entry introduces a control path."""
    import studio_members as sm

    entries = {}
    for record in records:
        who, data = record["source"], record["value"]
        if (not isinstance(data, dict) or "queue" not in data or not isinstance(data.get("originals"), dict)
                or who not in center.state.joined or who not in center.log.cards or record["scope"] != "studio"
                or not center.content.visible(record)):
            continue
        key, device = data.get("physical"), data.get("device")
        q = clean_queue(data["queue"])
        if (not q or "generation" not in q or "planId" in q
                or not isinstance(key, str) or key not in center.state.devices
                or center.state.plans.get(key, {}).get("migrated")
                or record["id"] != sm.digest([center.log.group, "queue-directory", who, key])
                or not isinstance(device, str) or not re.fullmatch("[A-Za-z0-9_-]{1,96}", device)):
            continue
        node = center.log.cards[who]["node"]
        refs = {r["sha"]: r for r in record["files"] if r["sha"] not in center.state.directory.retired}
        assets = {}
        for row in q["items"]:
            item = data["originals"].get(str(row["id"]))
            if (isinstance(item, dict) and isinstance(item.get("sha"), str) and item["sha"] in refs
                    and valid_filename(item.get("filename"))):
                uid = sm.digest([center.log.group, who, q["generation"], key, device, row["id"]])
                assets[uid] = dict(file=refs[item["sha"]], filename=item["filename"], plate=row["plate"],
                                   task=row["task"], entry=row["id"], taskId=uid)
        entries.setdefault(key, {})[node, device] = dict(queue=q, at=record["observed"], assets=assets)
    return entries


def departed(index, key):
    """Recover the last certified inventory of a removed installation.

    No member can sign on its behalf. The original journal decision is
    immutable, including any unresolved receipt. Absence of receipt
    evidence is deliberately different from a verified empty list.
    """
    import studio_members as sm
    from studio_plans import require

    result = {}
    for who in sorted(index.banned.intersection(index.legacy_actors.get(key, set()))):
        uid = sm.digest([index.group, "queue-directory", who, key])
        record = index.records.get(uid)
        if not record or record["deleted"]:
            result[who] = dict(by=who, device="", generation=None, revision=0, archive=None,
                               pending=[dict(kind="unreported")], items=[])
            continue
        value = record["value"]
        q = clean_queue(value.get("queue"))
        require(record["source"] == who == record["author"] and record["type"] == "directory"
                and record["scope"] == "studio" and value["physical"] == key and q
                and "generation" in q and "planId" not in q and isinstance(value.get("originals"), dict))
        pending = list(value.get("pending") or [])
        if value.get("pending") is None or value.get("dispatching") is not False or any(
                row.get("review") for row in q["items"]):
            pending.append(dict(kind="review"))
        if not q["items"] and not pending:
            continue
        files = {ref["sha"]: ref for ref in record["files"] if ref["sha"] not in index.directory.retired}
        rows = []
        for entry in q["items"]:
            original = value["originals"].get(str(entry["id"])) or {}
            task = sm.digest([index.group, who, q["generation"], key, value["device"], entry["id"]])
            rows.append(dict(id=entry["id"], taskId=task, task=entry["task"], plate=entry["plate"],
                             file=files.get(original.get("sha")), filename=original.get("filename"),
                             history=[who, q["generation"], entry["record"]] if entry["record"] else None))
        result[who] = dict(by=who, device=value["device"], generation=q["generation"], revision=q["revision"],
                           pending=pending, archive=sm.digest(record), items=rows)
    return result
