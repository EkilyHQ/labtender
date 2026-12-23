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


def legacy_bindings(center, configured):
    """Resolve old endpoint IDs for isolation only, never to grant a route."""
    names = {}
    def bind(device, key):
        if device and key in center.state.devices and names.setdefault(device, key) != key:
            names[device] = None  # A reused identifier cannot prove ownership.

    for key, desc in center.state.devices.items():
        bind(configured.get(key, {}).get("id"), key)
        bind(desc.get("aliases", {}).get(center.me), key)
        bind("studio_" + key[:32], key)
        guard = center.tasks.guards.get(key)
        if guard and guard["group"] == center.log.group:
            bind(guard.get("device"), key)
    for device, key in center.devices.identities().items():
        bind(device, key)
    return names


def unsettled_photos(index, who, prior, pending, completed=None):
    """A restored, older database cannot withdraw a known uncertain IPP send."""
    import studio_members as sm
    for receipt in prior["photoReceipts"]:
        if receipt["kind"] != "photo" or receipt in pending:
            continue
        uid = sm.digest([index.group, "photo-send", who, prior["generation"], receipt["attempt"]])
        row = index.records.get(uid)
        terminal = (completed or {}).get(uid)
        if row and row["source"] == who and not row["deleted"]:
            terminal = row["value"].get("photoSubmission")
        if (not terminal or terminal["physical"] != prior["physical"]
                or any(terminal[k] != receipt[k] for k in ("attempt", "sha", "media", "sent"))):
            yield receipt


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
    names = legacy_bindings(center, configured)
    uncertain, completed = {}, {}
    for row in scan.get("photos_sent", []):
        key = row["physical"]
        if center.state.devices.get(key, {}).get("kind") != "photo":
            continue
        if row["job"] is None:
            uncertain[key] = dict(kind="photo", **{k: row[k] for k in ("attempt", "sha", "media", "sent")})
        else:
            uid = sm.digest([center.log.group, "photo-send", center.me, scan["generation"], row["attempt"]])
            if row["job"] == 0:
                row = dict(row, job=None, status="not-sent")
            completed[uid] = row
            add("directory", uid, dict(physical=key, photoSubmission=row, generation=scan["generation"]),
                observed=row["sent"])
    busy = {device for device, q in scan.get("queues", {}).items()
            if q["items"] or scan.get("pending", {}).get(device)}
    busy.update(center.reprints.dispatching)
    unresolved = {names.get(d) for d in busy if configured.get(names.get(d), {}).get("id") != d}
    for key, desc in center.state.devices.items():
        if center.state.plans.get(key, {}).get("migrated"):
            continue
        photo = desc["kind"] == "photo"
        uid = sm.digest([center.log.group, "photo-receipts" if photo else "queue-directory", center.me, key])
        prior = center.state.records.get(uid)
        def incomplete():
            # A stale empty observation cannot stand in for a later failed
            # scan. Preserve the last identities, order and evidence in place.
            if prior and not any(r["sha"] in center.state.directory.retired for r in prior["files"]):
                add("directory", uid, dict(prior["value"], incomplete=True), files=prior["files"])
        device = configured.get(key, {}).get("id", "")
        raw = scan.get("queues", {}).get(device)
        pending = scan.get("pending", {}).get(device)
        blocked = None in unresolved or key in unresolved or device and names.get(device) != key
        if not device:
            # Only a completed read of an installation with no unmapped
            # jobs can certify the absence of a local queue. Losing a device
            # configuration never erases an earlier signed observation.
            if (blocked or "queues" not in scan or center.me in desc.get("aliases", {})
                    or prior and prior["value"]["device"]):
                incomplete()
                continue
            raw = dict(generation=scan["generation"], revision=0, items=[])
            pending = []
        elif blocked and pending is not None:
            pending = [*pending, dict(kind="unmapped")]
            for alias in sorted(busy):
                if alias != device and names.get(alias) == key:
                    pending.extend(dict(receipt, sourceDevice=alias)
                                   for receipt in scan["pending"].get(alias) or [])
        q = clean_queue(raw)
        if pending:
            # Telemetry time is already recorded in history. It must not
            # cause a fresh catalog decision on every printer heartbeat.
            pending = [{k: v for k, v in item.items() if k != "seen"} for item in pending]
        if not q:
            incomplete()
            continue
        dispatching = device in center.reprints.dispatching
        if photo:
            # IPP has no legacy queue. Use a distinct, backwards-readable
            # directory entry so old peers never expose it as a 3D task.
            if (q["items"] or pending is None or prior and prior["value"]["photoReceipts"] and
                    (prior["value"]["generation"], prior["value"]["device"]) != (q["generation"], device)):
                incomplete()
                continue
            if key in uncertain:
                pending.append(uncertain[key])
            if prior:
                pending.extend(unsettled_photos(center.state, center.me, prior["value"], pending, completed))
            add("directory", uid, dict(physical=key, device=device, generation=q["generation"],
                                       photoReceipts=pending, dispatching=dispatching))
            continue
        old = prior and prior["value"].get("queue")
        if old and (q["generation"] != old["generation"] or prior["value"]["device"] != device):
            if old["items"] or prior["value"].get("pending") != [] or prior["value"].get("dispatching"):
                incomplete()
                continue
        if old and old["generation"] == q["generation"] and (q["revision"] < old["revision"] or
                q["revision"] == old["revision"] and q != old):
            incomplete()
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
            surviving = {str(item["id"]): item for item in raw["items"]}
            known = {r["sha"]: r for r in prior["files"]}
            for entry, asset in prior["value"]["originals"].items():
                sha = asset["sha"]
                if entry not in surviving or sha in center.state.directory.retired:
                    continue
                if (surviving[entry].get("sha256") not in (None, sha)
                        or entry in originals and originals[entry]["sha"] != sha):
                    pending = [*(pending or []), dict(kind="review", entry=int(entry))]
                originals[entry] = asset
                refs[sha] = known[sha]
            used = {asset["sha"] for asset in originals.values()}
            refs = {sha: ref for sha, ref in refs.items() if sha in used}
        add("directory", uid, dict(physical=key, device=device, queue=q, originals=originals,
                                   pending=pending, dispatching=dispatching),
            files=refs.values())


def valid_filename(name):
    return isinstance(name, str) and 0 < len(name) <= 512 and not any(ch in name for ch in ("/", "\\", "\0"))


def validate_directory(index, who, entry, old):
    """Check source, order and original bindings before a voter accepts the page."""
    import studio_members as sm
    from studio_plans import require

    value = entry["value"]
    if "photoSubmission" in value:
        receipt = value["photoSubmission"]
        require(not old and not entry["deleted"] and entry["scope"] == "studio" and not entry["files"]
                and entry["id"] == sm.digest([index.group, "photo-send", who, value["generation"], receipt["attempt"]])
                and index.devices[value["physical"]]["kind"] == "photo" and receipt["physical"] == value["physical"]
                and GEN.fullmatch(value["generation"]) and GEN.fullmatch(receipt["attempt"])
                and (number(receipt["job"]) or receipt["job"] is None and receipt["status"] == "not-sent")
                and HEX.fullmatch(receipt["sha"])
                and number(receipt["sent"]) and isinstance(receipt["media"], str)
                and "queue" not in value and "photoReceipts" not in value)
        return
    require(not old or "photoSubmission" not in old["value"])
    if "photoReceipts" in value:
        key = value["physical"]
        require(entry["id"] == sm.digest([index.group, "photo-receipts", who, key])
                and entry["scope"] == "studio" and not entry["deleted"] and not entry["files"]
                and index.devices[key]["kind"] == "photo" and GEN.fullmatch(value["generation"])
                and "queue" not in value and type(value["dispatching"]) is bool
                and isinstance(value["photoReceipts"], list)
                and all(isinstance(r, dict) and isinstance(r.get("kind"), str) for r in value["photoReceipts"])
                and all(GEN.fullmatch(r["attempt"]) and HEX.fullmatch(r["sha"]) and number(r["sent"])
                        and isinstance(r["media"], str) for r in value["photoReceipts"] if r["kind"] == "photo")
                and (re.fullmatch("[A-Za-z0-9_-]{1,96}", value["device"])
                     or not value["device"] and all(r["kind"] == "photo" for r in value["photoReceipts"])))
        if old:
            previous = old["value"]
            require(who == old["source"] and not any(unsettled_photos(index, who, previous, value["photoReceipts"]))
                    and (not previous["photoReceipts"] or
                    (previous["generation"], previous["device"]) == (value["generation"], value["device"])))
        return
    require(not old or "photoReceipts" not in old["value"])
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


def inventory_record(index, who, key):
    import studio_members as sm
    kind = "photo-receipts" if index.devices[key]["kind"] == "photo" else "queue-directory"
    uid = sm.digest([index.group, kind, who, key])
    record = index.records.get(uid)
    if (record and not record["deleted"] and record["source"] == record["author"] == who
            and record["scope"] == "studio" and record["type"] == "directory"
            and record["value"].get("physical") == key
            and ("photoReceipts" if kind == "photo-receipts" else "queue") in record["value"]):
        return record


def issues(index, who, key, value, *, strict=True):
    """Check a signed observation against its own database and history."""
    import studio_members as sm

    q = value.get("queue")
    receipts = value.get("pending") if q else value["photoReceipts"]
    pending = [r if isinstance(r, dict) and isinstance(r.get("kind"), str) else dict(kind="review")
               for r in receipts or []]
    if receipts is None or value.get("dispatching") is not False or any(
            row.get("review") for row in (q["items"] if q else [])):
        pending.append(dict(kind="review"))
    if not strict:
        return pending
    gen = q["generation"] if q else value["generation"]
    page = index.coverage.get(sm.digest([index.group, "catalog", who, gen]))
    if (value.get("incomplete") or not page or not page["complete"] or page["source"] != who
            or value["device"] and key not in page["devices"]
            or not value["device"] and who in index.devices[key].get("aliases", {})):
        pending.append(dict(kind="incomplete"))
    for item in q["items"] if q else []:
        if not item["record"]:
            continue
        uid = sm.digest([index.group, "history", who, gen, item["record"]])
        record = index.records.get(uid)
        history = record["value"] if record and record["type"] == "history" else {}
        original = value["originals"].get(str(item["id"]))
        row = history.get("row", {})
        if (not history or record["deleted"] or record["scope"] != "studio" or record["source"] != who
                or history["physical"] != key or history["origin"] != who or history["generation"] != gen
                or row.get("id") != item["record"] or row.get("device") != value["device"]
                or history["status"] == "review" or not original
                or (row.get("slice") or {}).get("sha256") != original["sha"]):
            pending.append(dict(kind="history", entry=item["id"], record=item["record"]))
    return pending


def freeze_conflict(index, key, who, proof):
    """A later authentic stop receipt can veto an older directory, never replace it."""
    import studio_members as sm
    from studio_plans import FROZEN

    if (not proof or proof.get("by") != who or proof.get("group") != index.group
            or proof.get("physical") != key or proof.get("frozen") is not True):
        return False
    try:
        sm.verify(who, FROZEN, proof)
    except sm.INVALID:
        return False
    record = inventory_record(index, who, key)
    if not record or proof["missing"] or proof["pending"]:
        return True
    value = record["value"]
    q = value.get("queue") or dict(generation=value["generation"], revision=0, items=[])
    if (proof["generation"] != q["generation"] or proof["revision"] != q["revision"]
            or proof["device"] != value["device"] or len(proof["items"]) != len(q["items"])):
        return True
    refs = {r["sha"]: r for r in record["files"]}
    for row, signed in zip(q["items"], proof["items"]):
        item = signed["item"]
        uid = sm.digest([index.group, who, q["generation"], key, value["device"], row["id"]])
        history = [who, q["generation"], row["record"]] if row["record"] else None
        original = value["originals"].get(str(row["id"]))
        if (not original or row["id"] != signed["id"] or uid != signed["taskId"] or item["attachments"]
                or row["task"] != item["task"] or row["plate"] != item["plate"] or item["history"] != history
                or refs.get(original["sha"]) != item["file"] or original["filename"] != item["filename"]):
            return True
    return False


def departed(index, key, *, strict=True):
    """Recover the last certified inventory of a removed installation.

    No member can sign on its behalf. The original journal decision is
    immutable, including any unresolved receipt. Absence of receipt
    evidence is deliberately different from a verified empty list.
    """
    import studio_members as sm
    from studio_plans import require

    result = {}
    photo = index.devices[key]["kind"] == "photo"
    if photo and not strict:
        return result  # Historic IPP cutovers used only live freeze proofs.
    for who in sorted(index.banned.intersection(index.legacy_actors.get(key, set()))):
        record = inventory_record(index, who, key)
        if not record:
            result[who] = dict(by=who, device="", generation=None, revision=0, archive=None,
                               pending=[dict(kind="unreported")], items=[])
            continue
        value = record["value"]
        q = (dict(items=[], revision=0, generation=value["generation"]) if photo else
             clean_queue(value.get("queue")))
        require(q and "generation" in q and "planId" not in q
                and (photo or isinstance(value.get("originals"), dict)))
        pending = issues(index, who, key, value, strict=strict)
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
