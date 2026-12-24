"""Deterministic studio operations. No device access and no clock reads here.

One certified operation changes a whole plan, including both sides of a move.
Task identities outlive queue positions, printers and local SQLite row numbers.
The only way out of 'uncertain' is a matching device observation.
"""
import copy
import re

import studio_members as sm

SCOPE = "devices-tasks-and-studio-data/v1"
CONSENT = b"studio-consent"
COMMAND = b"studio-operation"
FROZEN = b"studio-inventory"
# Legacy endpoints address entries by integer alone. Keep imported entries
# and revisions above all old IDs, including ones removed before cutover.
# These integers travel through JavaScript, so stay below 2**53.
PLAN_BASE = 1 << 40
SHA = sm.studio.SEAL
ID = sm.studio.NODE
CONFLICT = "任务已变化，请核对最新顺序后重试"
HOLD = "上次操作的设备回执尚未确认，请先核对设备。不会自动重发。"
LOCKED = "这台设备还需要核对原队列，暂时只能查看"
SUBJECTS = {"start", "pause", "resume", "stop", "cancel", "photo", "light", "sound", "speed", "unload"}
# Only business records already accepted into this group's signed journal
# participate in the upgrade. Never turn a host service, permission, local
# cache, private sample or another group's recovery store into shared data.
BUSINESS = frozenset({"history", "material", "slot", "usage", "correction", "file", "attachment",
                      "sample", "template", "model", "directory", "device", "draft", "trash"})


class Conflict(ValueError):
    pass


def require(ok, detail=CONFLICT):
    if not ok:
        raise Conflict(detail)


def majority(voters, signers):
    return len(set(voters).intersection(signers)) * 2 > len(voters)


RETIRE = b"studio-controlled-retirement/v1"
RETIRE_CHECK = "请核对旧入口已冻结、至少两台保留主机各有完整可读的资料和队列，且没有待确认的执行"


def retirement(state, by, target, version, voters):
    """Bind independent recovery receipts to one certified handover.

    This is a planned withdrawal under the operator's physical custody. It cannot
    clear a prior rotation, settle a lost acknowledgement or imply custody on
    ordinary removal. Unrelated telemetry must not invalidate these receipts.
    """
    survivors = set(state.joined) - state.banned - {target}
    require(by in survivors and state.authorized(target) and len(survivors) >= 2
            and state.automatic and len(voters) == min(len(survivors), max(3, len(state.voters)))
            and set(voters) <= survivors and voters == sorted(set(voters))
            and set(state.devices) == set(state.plans), RETIRE_CHECK)
    profiles = {}
    pages = [p for p in state.coverage.values() if p["source"] == target]
    require(pages and all(p["complete"] for p in pages), RETIRE_CHECK)
    for key, desc in state.devices.items():
        plan = state.plans[key]
        require(plan["migrated"] and not plan["active"] and not desc["rotate"], RETIRE_CHECK)
        frozen = state.frozen_sources.get(key, {})
        # A source that held an old database must have certified the exact
        # generation, even when its final signed queue was empty.
        if target in desc.get("aliases", {}) or (target in frozen and frozen[target][1]):
            require(target in frozen and frozen[target][1] and any(
                p["generation"] == frozen[target][0] and key in p["devices"] for p in pages), RETIRE_CHECK)
        profiles[key] = [desc["profile"], desc["revision"], plan["planId"], plan["revision"],
                         sm.digest(plan["items"])]
    # The head commits to every pinned business page, ordering and receipt.
    # Local writes after that checkpoint can still be repaired on reconnect.
    return dict(group=state.group, membership=version, epoch=state.epoch, by=by, target=target,
                custody=True, voters=voters, snapshot=sm.digest([state.head, state.pinned, profiles]))


def verify_retirement(state, cmd):
    data = cmd["data"]
    require(set(data) == {"target", "voters", "receipts", "custody"} and data["custody"] is True)
    target, receipts = data["target"], data["receipts"]
    request = retirement(state, cmd["by"], target, cmd["membership"], data["voters"])
    # Storage and voting are distinct. The journal still needs the original
    # and successor majorities, regardless of which peers supplied copies.
    require(isinstance(receipts, dict) and len(receipts) >= 2
            and set(receipts) <= set(state.joined) - state.banned - {target},
            RETIRE_CHECK)
    for peer, proof in receipts.items():
        require(isinstance(proof, dict) and set(proof) == {"request", "at", "signature"}
                and proof["request"] == sm.digest(request) and type(proof["at"]) is int
                and -60 <= cmd["at"] - proof["at"] <= 300, RETIRE_CHECK)
        sm.verify(peer, RETIRE, proof)


def enrollment(secret, ledger):
    who = sm.raw(secret).hex()
    card = ledger.active[who]
    return sm.signed(secret, CONSENT, dict(group=ledger.group, who=who, scope=SCOPE,
                                           identity=sm.fingerprint(card)))


def check_consent(consent, ledger, *, live=True):
    who = consent["who"]
    card = (ledger.active if live else ledger.cards)[who]
    require(set(consent) == {"group", "who", "scope", "identity", "signature"}
            and consent["group"] == ledger.group and consent["scope"] == SCOPE
            and consent["identity"] == sm.fingerprint(card))
    sm.verify(who, CONSENT, consent)
    return who


def blob(ref):
    require(set(ref) == {"sha", "size"} and SHA.fullmatch(ref["sha"])
            and type(ref["size"]) is int and 0 < ref["size"] <= 8 * 1024**3)
    return ref


def empty_plan():
    return dict(revision=0, last=0, items=[], active=None, migrated=False, mapping={})


def public_queue(plan, *, detail=False):
    items = []
    for row in plan["items"]:
        item = {k: row[k] for k in ("id", "taskId", "task", "plate", "seconds")}
        # A queue slice is self-contained. A source history ID is never
        # interpreted in a different installation's namespace.
        item["record"] = None
        if detail:
            item["sha256"] = row["file"]["sha"]
        if plan["active"] and plan["active"]["taskId"] == row["taskId"]:
            item["review"] = True
        items.append(item)
    return dict(planId=plan["planId"], revision=plan["revision"], items=items)


def item_fields(item):
    require(set(item) == {"task", "plate", "seconds", "file", "filename", "limits",
                          "attachments", "history"} and blob(item["file"])
            and type(item["plate"]) is int and 0 < item["plate"] <= 10000
            and isinstance(item["task"], str) and 0 < len(item["task"]) <= 512
            and isinstance(item["filename"], str) and 0 < len(item["filename"]) <= 512
            and not any(x in item["filename"] for x in ("/", "\\", "\0"))
            and isinstance(item["limits"], dict) and len(sm.canonical(item["limits"])) <= 32768
            and isinstance(item["attachments"], list) and len(item["attachments"]) <= 32
            and all(blob(x) for x in item["attachments"]))
    return item


def expected(plan, rev):
    require(plan["migrated"], LOCKED)
    require(not plan["active"], HOLD)
    require(type(rev) is int and plan["revision"] == rev)


class Index:
    def __init__(self, log):
        self.group = log.group
        self.founder = log.events[log.group]["card"]["signing"]
        self.voters = [self.founder]
        self.automatic = True
        self.streams = False
        self.rolling_streams = False
        self.recovery_protocol = False
        self.pinned = {}
        self.placed_at = 0
        self.policy_revision = 0
        self.epoch = 0
        self.joined = {}
        self.banned = set()
        self.admitted_at = {}
        self.retired_at = {}
        self.retirements = {}
        self.devices = {}
        # Installations that could have had a legacy plan for each device.
        # Removal cannot certify that the legacy queue had been empty.
        self.legacy_actors = {}
        self.frozen_sources = {}
        self.domains = {}
        self.domain_revision = 0
        self.plans = {}
        self.tasks = {}
        self.attempts = {}
        self.compute = {}
        self.records = {}
        self.imported = {}
        from studio_directory import Directory
        self.directory = Directory()
        self.revisions = {}
        self.coverage = {}
        self.operations = {}
        self.queue_ops = {}
        self.head = log.group
        self.slot = self.updated = 0

    @property
    def required_protocols(self):
        """An admitted node must be able to replay the entire certified prefix."""
        return {name for name, used in (("streams", self.rolling_streams), ("retire", self.retirements),
                                         ("recovery", self.recovery_protocol)) if used}

    def authorized(self, who):
        return who in self.joined and who not in self.banned

    def witnessed(self, who, slot):
        """Historical authorship never confers present-day authority."""
        return (who in self.admitted_at and self.admitted_at[who] <= slot
                and slot < self.retired_at.get(who, self.slot + 1))

    def active(self, ledger):
        return set(self.joined).intersection(ledger.active) - self.banned

    def edit_plan(self, key):
        require(key in self.devices)
        self.plans = self.plans.copy()
        plan = self.plans[key] = copy.deepcopy(self.plans.get(key, empty_plan()))
        return plan

    def transition(self, cmd, log, *, live):
        who, kind, data = cmd["by"], cmd["kind"], cmd["data"]
        require(set(cmd) == {"group", "by", "kind", "op", "data", "membership", "epoch", "at", "signature"}
                and cmd["group"] == self.group and who in log.cards and isinstance(data, dict)
                and ID.fullmatch(cmd["op"]) and cmd["op"] not in self.operations
                and cmd["epoch"] == self.epoch and type(cmd["at"]) is int and cmd["at"] > 0)
        sm.verify(who, COMMAND, cmd)
        if live:
            require(cmd["membership"] == log.version and who in log.active,
                    "成员授权已变化，请重新核对")
        boot = not self.joined and who == self.founder and kind == "admit"
        require(boot or self.authorized(who), "工作室共享尚未授权")
        new = copy.copy(self)
        new.slot += 1
        new.updated = max(self.updated, cmd["at"])
        new.head = sm.digest([self.head, new.slot, cmd])
        result = {"slot": new.slot}
        if kind == "admit":
            required = self.required_protocols
            if self.streams or required:
                from studio_events import check_capability, check_rollout
                require(set(data) == {"consent", "supports"})
                data, proof = data["consent"], data["supports"]
            key = check_consent(data, log, live=live)
            if required:
                check_rollout(key, data, proof, cmd["membership"], features=required | {"streams"})
            elif self.streams:
                check_capability(key, data, proof)
            require(key not in self.joined and key not in self.banned and (not boot or key == who))
            new.joined = self.joined | {key: data}
            new.admitted_at = self.admitted_at | {key: new.slot}
            new.legacy_actors = {k: v | {key} for k, v in self.legacy_actors.items()}
            new.epoch += 1
        elif kind == "streams":
            from studio_events import check_capability, check_rollout
            require(not self.streams)
            if set(data) == {"rolling"}:
                # Feature declarations never substitute for the journal's
                # independent majority certificate. No voter is removed here.
                proofs = data["rolling"]
                require(isinstance(proofs, dict) and who in proofs
                        and len(self.voters) >= min(3, len(self.joined) - len(self.banned))
                        and set(proofs) <= set(self.voters) and majority(self.voters, proofs))
                for member, proof in proofs.items():
                    require(self.authorized(member) and (not live or member in log.active))
                    check_rollout(member, self.joined[member], proof, cmd["membership"], index=self,
                                  features=self.required_protocols | {"streams"})
                new.rolling_streams = True
            else:
                require(set(data) == set(self.joined)-self.banned)
                for member, proof in data.items():
                    check_capability(member, self.joined[member], proof)
            new.streams = new.slot
        elif kind == "pin":
            from studio_events import pin
            require(self.streams and set(data) == {"pages"})
            pin(new, data["pages"])
        elif kind in ("council", "revoke", "retire"):
            voters = data["voters"]
            if "automatic" in data:
                require(kind == "council" and type(data["automatic"]) is bool
                        and set(data) == {"automatic", "voters"})
                new.automatic = data["automatic"]
                new.policy_revision += 1
            require(isinstance(voters, list) and voters == sorted(set(voters))
                    and 1 <= len(voters) <= 13 and all(self.authorized(k) for k in voters))
            if kind in ("revoke", "retire"):
                target = data["target"]
                require(self.authorized(target) and target not in voters and target != who)
                new.banned = self.banned | {target}
                new.retired_at = self.retired_at | {target: new.slot}
                # No password (nor a password verifier) in this log. The old
                # profile stays quarantined until an independent rotation.
                if kind == "retire":
                    verify_retirement(self, cmd)
                    new.retirements = self.retirements | {target: cmd["membership"]}
                else:
                    new.devices = {k: dict(v, rotate=True) if v["credential"] else v
                                   for k, v in self.devices.items()}
            if self.streams:
                require(len(voters) >= min(3, len(self.voters), len(new.joined)-len(new.banned)))
            if live:
                require(set(voters) <= self.active(log))
            require(voters != self.voters or kind in ("revoke", "retire") or new.automatic != self.automatic)
            new.voters = voters
            new.placed_at = cmd["at"] if len(self.voters) >= 3 else 0
            new.epoch += 1
        elif kind == "domains":
            groups = data["domains"]
            require(set(data) == {"domains", "revision"} and data["revision"] == self.domain_revision
                    and set(groups) == set(self.joined) - self.banned
                    and all(isinstance(v, str) and v == v.strip() and len(v) <= 48
                            and (not v or v.isprintable()) for v in groups.values()))
            new.domains = dict(groups)
            new.domain_revision += 1
        elif kind == "profile":
            key = data["physical"]
            prior = self.devices.get(key, {})
            require(set(data) == {"physical", "name", "kind", "driver", "model", "credential",
                                  "revision", "profile", "source", "device"}
                    and SHA.fullmatch(key) and SHA.fullmatch(data["profile"])
                    and (data["kind"], data["driver"], data["credential"]) in
                        {("3d", "bambu", True), ("photo", "ipp", False)} and type(data["credential"]) is bool
                    and prior.get("kind", data["kind"]) == data["kind"]
                    and data["revision"] == prior.get("revision", 0) + 1
                    and data["profile"] != prior.get("profile")
                    and all(isinstance(data[x], str) and len(data[x]) <= 128
                            for x in ("model", "name", "device", "driver"))
                    and data["source"] == who)
            active = self.plans.get(key, {}).get("active")
            # Rotation after a removal may be the only way to observe a
            # unique running job again. Keep the consumed attempt, old
            # inspection and send fence intact. Never grant another sender.
            require(not active or (prior.get("rotate") and active["state"] == "uncertain"
                    and active["action"] == "start" and prior["model"] == data["model"]), HOLD)
            # A replacement code is verified on a temporary connection. Its
            # holder neither owns a legacy database nor renames the old one.
            aliases = dict(prior.get("aliases", {}))
            if not prior.get("rotate"):
                aliases[who] = data["device"]
            new.devices = self.devices | {key: dict(data, rotate=False, aliases=aliases,
                rotated=bool(prior.get("rotate") or prior.get("rotated")))}
            if not prior:
                new.legacy_actors = self.legacy_actors | {key: set(self.joined) - self.banned}
        elif kind == "migrate":
            # Only voters which understand the additional evidence may
            # certify this first cutover. An older reader sees neither a
            # top-level physical key nor plans and refuses the proposal.
            recovery = set(data) == {"recovery"}
            if recovery:
                data = data["recovery"]
                require(isinstance(data, dict) and any(self.banned.intersection(
                    self.legacy_actors.get(p["physical"], set())) for p in data.get("plans", [data])))
                new.recovery_protocol = True
            if "plans" in data:
                plans = data["plans"]
                remaining = sorted(k for k in self.devices if not self.plans.get(k, {}).get("migrated"))
                require(self.streams and set(data) == {"plans"} and remaining and isinstance(plans, list)
                        and [row["physical"] for row in plans] == remaining)
                # Copy-on-write. No plan is published unless all source
                # signatures, orders, constraints and receipt checks pass.
                result = dict(plans={})
                for row in plans:
                    key = row["physical"]
                    sub = dict(cmd, data=row, op=sm.digest([cmd["op"], key])[:32])
                    result["plans"][key] = new.migrate(sub, log, live, recovery=recovery)
            else:
                result = new.migrate(dict(cmd, data=data), log, live, recovery=recovery)
        elif kind == "queue":
            result = new.queue(cmd)
        elif kind in ("claim", "consume", "release", "withdraw", "receipt"):
            result = new.attempt(cmd)
        elif kind == "compute":
            require(not self.streams)
            result = new.calculation(cmd)
        elif kind in ("seed", "organize"):
            result = self.directory.apply(new, cmd)
        elif kind == "correct":
            from studio_usage import correct
            result = correct(new, cmd)
        elif kind == "annotate":
            from studio_data import annotate
            result = annotate(new, cmd, log.cards[who]["name"])
        elif kind == "catalog":
            require(not self.streams)
            result = new.catalog(cmd)
        else:
            raise Conflict("无法识别的工作室操作")
        new.operations = self.operations | {cmd["op"]: (sm.digest([who, kind, cmd["data"]]), result)}
        return new, result

    def insert(self, plan, item, uid, cmd, physical, pos=None, source=None):
        require(item["file"]["sha"] not in self.directory.retired, "文件已从工作室移除，请选择其他原件")
        require(len(plan["items"]) < 100, "每台打印机最多可排 100 项任务")
        plan["last"] += 1
        task = dict(item_fields(item), taskId=uid, id=plan["last"])
        plan["items"].insert(len(plan["items"]) if pos is None else pos, task)
        old = self.tasks.get(uid, {})
        self.tasks[uid] = dict(task, physical=physical, source=source or old.get("source") or cmd["by"],
                               created=old.get("created", cmd["at"]), changed=cmd["at"], status="queued")
        return task

    def migrate(self, cmd, log, live, *, recovery=False):
        data = cmd["data"]
        key = data["physical"]
        plan = self.edit_plan(key)
        require(not plan["migrated"] and data["confirmed"] is True)
        origins, items, queues = set(), {}, []
        for proof in data["sources"]:
            who, generation, device = proof["by"], proof["generation"], proof["device"]
            sm.verify(who, FROZEN, proof)
            require(proof["group"] == self.group and proof["membership"] == cmd["membership"]
                    and proof["physical"] == key and proof["epoch"] == self.epoch
                    and proof["frozen"] is True and not proof["pending"] and not proof["missing"]
                    and self.authorized(who) and ID.fullmatch(generation) and who not in origins,
                    "仍有未冻结的旧入口、缺少原件或回执待核对")
            origins.add(who)
            require(type(proof["revision"]) is int and 0 <= proof["revision"] < PLAN_BASE)
            ids = []
            for entry in proof["items"]:
                require(type(entry["id"]) is int and 0 < entry["id"] <= proof["revision"])
                uid = sm.digest([self.group, who, generation, key, device, entry["id"]])
                require(uid not in items and uid == entry["taskId"])
                ids.append(uid)
                items[uid] = (entry["item"], who)
                plan["mapping"][uid] = [who, generation, device, entry["id"], proof["revision"]]
            if ids:
                queues.append(ids)
        require(origins == set(self.joined) - self.banned and
                (not live or origins == set(log.active)), "请先核对所有成员上的旧队列，完成升级并冻结旧入口")
        self.frozen_sources = self.frozen_sources | {key: {
            p["by"]: (p["generation"], p["device"], p["revision"]) for p in data["sources"]}}
        # A removed source cannot sign a new freeze. Its last certified
        # inventory must still appear in full, with matching files and no
        # unresolved sends. Never silently lose it on a later cutover.
        from studio_queue_view import departed
        # Already committed v1 cutovers predate archived inventories. Never
        # invalidate their original signed decisions during a cold open.
        require(not live or recovery or not self.banned.intersection(self.legacy_actors.get(key, set())),
                "请使用支持核对离线原队列的成员完成切换")
        archived = departed(self, key, strict=live or recovery) if live or recovery or "archives" in data else {}
        supplied = data.get("archives", [])
        require(isinstance(supplied, list) and len(supplied) == len(archived)
                and {r["by"] for r in supplied} == set(archived))
        for proof in supplied:
            who = proof["by"]
            row = archived[who]
            require(not row["pending"] and not proof["missing"] and not proof["pending"]
                    and all(proof[k] == row[k] for k in ("archive", "generation", "revision", "device"))
                    and proof["physical"] == key and proof["group"] == self.group
                    and proof["membership"] == cmd["membership"] and proof["epoch"] == self.epoch
                    and len(proof["items"]) == len(row["items"]), HOLD)
            ids = []
            for src, entry in zip(row["items"], proof["items"]):
                uid, item = src["taskId"], entry["item"]
                require(uid not in items and uid == entry["taskId"] and src["id"] == entry["id"]
                        and src["file"] and src["filename"]
                        and all(item[k] == src[k] for k in ("file", "plate", "task", "history", "filename"))
                        and not item["attachments"])
                ids.append(uid)
                items[uid] = (item, who)
                plan["mapping"][uid] = [who, row["generation"], row["device"], entry["id"], row["revision"]]
            if ids:
                queues.append(ids)
        require(self.devices[key]["kind"] == "3d" or not items)
        order = data["order"]
        require(len(order) == len(items) and set(order) == set(items)
                and all([k for k in order if k in seq] == seq for seq in queues),
                "请核对合并顺序，各原队列内的先后顺序需保持不变")
        plan.update(planId=sm.digest([self.group, key, cmd["op"]]), last=PLAN_BASE)
        self.tasks = self.tasks.copy()
        for uid in order:
            item, who = items[uid]
            self.insert(plan, item, uid, cmd, key, source=who)
        plan.update(migrated=True, revision=PLAN_BASE + 1)
        if self.streams:
            stamps = {r["by"]: sm.digest({k: v for k, v in r.items()
                      if k not in ("signature", "frozen")}) for r in [*data["sources"], *supplied]}
            plan["cutover"] = dict(snapshot=sm.digest(stamps), order=order)
        return public_queue(plan, detail=True)

    def queue(self, cmd):
        data = cmd["data"]
        key, action = data["physical"], data["action"]
        if "intent" in data:
            require(SHA.fullmatch(data["intent"]))
        self.queue_ops = self.queue_ops | {cmd["op"]: (key, data.get("intent"))}
        plan = self.edit_plan(key)
        require(self.devices[key]["kind"] == "3d")
        expected(plan, data["revision"])
        items = plan["items"]
        self.tasks = self.tasks.copy()
        out = dict(status=action, device=key)
        if action == "reordered":
            ids = data["entries"]
            mapping = {t["id"]: t for t in items}
            require(ids and set(ids) == set(mapping) and len(ids) == len(items))
            plan["items"] = [mapping[k] for k in ids]
        elif action == "added":
            uid = sm.digest([self.group, cmd["by"], cmd["op"]])
            self.insert(plan, data["item"], uid, cmd, key)
            out.update(taskId=uid)
        else:
            index = next((i for i, item in enumerate(items) if item["id"] == data["entry"]), None)
            require(index is not None)
            old = items.pop(index)
            uid = old["taskId"]
            require(uid == data["taskId"])
            out.update(entry=old["id"])
            if action == "position":
                pos = data["position"]
                require(type(pos) is int and 0 <= pos <= len(items))
                items.insert(pos, old)
            elif action in ("removed", "replaced", "moved"):
                self.tasks[uid] = dict(self.tasks[uid], status=action, changed=cmd["at"])
                if action != "removed":
                    item = data["item"]
                    dest, pos, target = plan, index, key
                    if action == "moved":
                        target = data["target"]
                        require(target != key and item["file"] == old["file"]
                                and item["plate"] == old["plate"] and item["attachments"] == old["attachments"])
                        dest = self.edit_plan(target)
                        require(self.devices[target]["kind"] == "3d")
                        expected(dest, data["targetRevision"])
                        pos = len(dest["items"])
                        dest["revision"] += 1
                    else:
                        uid = sm.digest([self.group, cmd["by"], cmd["op"]])
                    current = self.insert(dest, item, uid, cmd, target, pos)
                    out.update(newEntry=current["id"], position=pos+1,
                               sha256=item["file"]["sha"], plate=item["plate"])
                    if dest is not plan:
                        out.update(targetDevice=target, targetQueue=public_queue(dest, detail=True))
            else:
                raise Conflict("未知任务操作")
        plan["revision"] += 1
        return out | dict(queue=public_queue(plan, detail=True))

    def attempt(self, cmd):
        data, kind, who = cmd["data"], cmd["kind"], cmd["by"]
        key, ident = data["physical"], data["attempt"]
        require(SHA.fullmatch(key) and ID.fullmatch(ident))
        plan = self.edit_plan(key)
        profile = self.devices[key]
        active = plan["active"]
        self.attempts = self.attempts.copy()
        self.tasks = self.tasks.copy()
        if kind == "claim":
            expected(plan, data["revision"])
            require(ident not in self.attempts and not profile["rotate"] and
                    data["profile"] == profile["profile"] and data["action"] in SUBJECTS
                    and data["confirmed"] is True and SHA.fullmatch(data["inspection"])
                    and 0 <= cmd["at"] - data["observed"] <= 45,
                    "请重新核对实机、任务和耗材后确认")
            uid = data["taskId"]
            require(data["expires"] >= cmd["at"] and data["expires"] <= cmd["at"] + 180)
            require((profile["kind"] == "photo") == (data["action"] == "photo"))
            if data["action"] == "photo":
                # Only the input fingerprint and print options survive.
                # The original image remains a one-shot local upload.
                require(uid is None and data["entry"] is None and SHA.fullmatch(data["sha"])
                        and data["media"] in ("na_index-4x6_4x6in", "oe_photo_3x3in")
                        and not plan["items"] and plan.get("holdUntil", 0) <= cmd["at"], HOLD)
            elif data["action"] == "start":
                require(plan.get("holdUntil", 0) <= cmd["at"], "刚提交过打印请求，请先核对实机")
                require(SHA.fullmatch(uid) and SHA.fullmatch(data["sha"]) and data["plate"] > 0
                        and isinstance(data["slots"], list) and SHA.fullmatch(data["rolls"])
                        and SHA.fullmatch(data["bed"]) and data["expires"] >= cmd["at"])
                if data["entry"] is not None:
                    require(plan["items"])
                    first = plan["items"][0]
                    require((uid, data["entry"], data["sha"], data["plate"]) ==
                            (first["taskId"], first["id"], first["file"]["sha"], first["plate"]))
                else:
                    require(uid == sm.digest([self.group, who, ident]) and uid not in self.tasks)
                    item = item_fields(data["item"])
                    require(data["sha"] == item["file"]["sha"] and data["plate"] == item["plate"])
                    self.tasks[uid] = dict(item, taskId=uid, physical=key, source=who, created=cmd["at"])
                self.tasks[uid] = dict(self.tasks[uid], status="confirmed", changed=cmd["at"])
            else:
                require(uid is None and data["entry"] is None and data["action"] in ("speed", "sound", "light"))
                if data["action"] == "speed":
                    require(type(data["target"]) is int and 1 <= data["target"] <= 4
                            and type(data["previous"]) is int and 1 <= data["previous"] <= 4
                            and data["target"] != data["previous"] and SHA.fullmatch(data["job"]))
                else:
                    require(type(data["target"]) is bool and data["job"] is None)
            row = dict(data, owner=who, epoch=self.epoch, membership=cmd["membership"],
                       state="claimed", claimed=cmd["at"])
            plan["active"] = row
        else:
            require(active and active["attempt"] == ident, HOLD)
            if kind == "withdraw":
                # Only revoke an unconsumed permit. A racing consume must win
                # or lose the *same* log slot. No timer frees a possible send.
                require(active["state"] == "claimed" and active["expires"] < cmd["at"]
                        and data["revision"] == plan["revision"] == active["revision"], HOLD)
            elif kind != "receipt":
                require(active["owner"] == who and active["state"] == "claimed", HOLD)
            if kind == "consume":
                require(active["epoch"] == self.epoch and active["membership"] == cmd["membership"]
                        and active["profile"] == profile["profile"] and not profile["rotate"]
                        and active["expires"] >= cmd["at"]
                        and data["inspection"] == active["inspection"]
                        and data["revision"] == plan["revision"] == active["revision"]
                        and data["sequence"] and data["name"] and SHA.fullmatch(data["command"]),
                        "检查结果或工作室授权已变化，请重新确认")
                row = dict(active, state="uncertain", consumed=cmd["at"],
                           sequence=data["sequence"], name=data["name"], command=data["command"])
                plan["active"] = row
            elif kind in ("release", "withdraw"):
                row = dict(active, state="not_sent", finished=cmd["at"])
                plan["active"] = None
            else:
                require(active["state"] == "uncertain" and data["verified"] is True
                        and data["command"] == active["command"] and data["sequence"] == active["sequence"]
                        and data["name"] == active["name"] and data["result"] in ("started", "accepted", "rejected")
                        and data["observed"] >= active["consumed"] and data["observed"] <= cmd["at"] + 5, HOLD)
                if who != active["owner"]:
                    require(active["action"] == "start" and data["result"] == "started"
                            and re.search(r"-R[0-9a-f]{12}-" + active["sha"][:8] + r"(?:\.gcode\.3mf)?$",
                                          active["name"]), HOLD)
                row = dict(active, state=data["result"], witness=who,
                           observed=data["observed"], finished=cmd["at"])
                plan["active"] = None
                if active["action"] == "photo":
                    require(who == active["owner"] and data["result"] == "accepted"
                            and type(data.get("job")) is int and data["job"] > 0, HOLD)
                    row["job"] = data["job"]
                    plan["holdUntil"] = cmd["at"] + 5
                if active["action"] == "start":
                    # Existing two-minute post-send interlock is per physical device,
                    # including the few seconds before the first busy telemetry.
                    plan["holdUntil"] = cmd["at"] + 121
                if active["entry"] is not None and row["state"] in ("started", "accepted"):
                    require(plan["items"][0]["taskId"] == active["taskId"])
                    plan["items"].pop(0)
            if uid := row["taskId"]:
                state = row["state"]
                if row["entry"] is not None and state in ("not_sent", "rejected"):
                    state = "queued"
                self.tasks[uid] = dict(self.tasks[uid], status=state, changed=cmd["at"], attempt=ident)
            plan["revision"] += 1
        self.attempts[ident] = row
        return dict(attempt=ident, state=row["state"], queue=public_queue(plan))

    def shared_files(self):
        """Only independent catalog originals may be reused by a new task.

        Record updates are copy-on-write. Cache the lookup per immutable page
        so enumerating thousands of analysis results does not rescan the log.
        """
        cached = getattr(self, "_file_lookup", None)
        if not cached or cached[0] is not self.records:
            files = {}
            for row in self.records.values():
                if (row["type"] in ("file", "attachment") and not row["deleted"]
                        and row["scope"] == "studio"):
                    sha = row["value"]["file"]["sha256"]
                    for ref in row["files"]:
                        if ref["sha"] == sha:
                            files[sha] = ref
            self._file_lookup = self.records, files
        return self._file_lookup[1]

    def reusable(self, sha):
        tree = self.directory
        return (sha in self.shared_files() and sha not in tree.retired and sha not in tree.trash
                and not tree.hidden_by(tree.placements.get(sha, 0)))

    def calculation(self, cmd):
        from studio_workloads import inputs_current
        data, who = cmd["data"], cmd["by"]
        def participant(key):
            return self.witnessed(key, cmd["base"]) if "base" in cmd else self.authorized(key)
        uid, action = data["id"], data["action"]
        require(ID.fullmatch(uid))
        old = self.compute.get(uid)
        if action == "create":
            kind = data["kind"]
            fields = {"id", "action", "kind", "version", "target", "name", "input", "attachments", "parameters"}
            if kind == "train":
                fields.add("samples")
                require(type(data["samples"]) is dict and 0 < len(data["samples"]) <= 500)
            require(set(data) == fields and not old and kind in ("train", "slice", "analysis", "draft")
                    and blob(data["input"]) and isinstance(data["parameters"], dict)
                    and isinstance(data["attachments"], list) and len(data["attachments"]) <= 16
                    and all(blob(x) and self.reusable(x["sha"]) and self.shared_files()[x["sha"]] == x
                            for x in data["attachments"])
                    and isinstance(data["version"], str) and 0 < len(data["version"]) <= 128
                    and inputs_current(self, data))
            provider = data["parameters"].get("provider")
            if kind in ("train", "analysis"):
                require(not data["attachments"]
                        and provider == {"analysis": "filament-analysis", "train": "bed-trainer"}[kind])
            else:
                require(provider not in ("bed-trainer", "filament-analysis"))
            require(not data.get("target") or participant(data["target"]))
            require(not data.get("name") or (isinstance(data["name"], str) and data["name"].isprintable()
                    and len(data["name"]) <= 120 and "/" not in data["name"] and "\\" not in data["name"]))
            row = dict(data, source=who, attempt=None, worker=None, progress=0,
                       status="saved" if data["kind"] == "draft" else "waiting")
        else:
            require(old and old["status"] not in ("done", "cancelled")
                    and data["previous"] == old["attempt"] and inputs_current(self, old))
            if action == "start":
                require(old["kind"] == "draft" and old["status"] == "saved" and
                        data["input"] == old["input"]["sha"] and data["version"] == old["version"])
                row = dict(old, kind="slice", status="waiting", submittedBy=who)
            elif action == "cancel":
                row = dict(old, status="cancelled")
            elif action == "assign":
                require(old["status"] in ("waiting", "running") and ID.fullmatch(data["attempt"]) and data["attempt"] != old["attempt"]
                        and participant(data["worker"]) and old["kind"] in ("train", "slice", "analysis"))
                require(data["attempt"] not in old.get("attempts", [])
                        and (not old.get("target") or old["target"] == data["worker"]))
                row = dict(old, worker=data["worker"], attempt=data["attempt"], status="running",
                           count=old.get("count", 0)+1, attempts=[*old.get("attempts", []), data["attempt"]])
            else:
                require(old["worker"] == who and old["attempt"] and old["status"] == "running")
                if action == "progress":
                    require(old["progress"] <= data["progress"] < 100)
                    row = dict(old, progress=data["progress"], checkpoint=data.get("checkpoint"))
                elif action == "finish":
                    ref = blob(data["result"])
                    require(ref["sha"] == data["details"]["sha256"] and ref["size"] == data["details"]["size"]
                            and (old["kind"] != "slice" or data["details"]["plate"] == int(old["parameters"]["plate"])))
                    row = dict(old, progress=100, status="done", result=ref, details=data["details"])
                else:
                    require(action == "failed")
                    row = dict(old, status="failed")
        # Projection only. A signed checkpoint can repeat its percentage,
        # phase and wall time. Its identity survives replay and pinning.
        event = (who, cmd.get("seq", cmd["op"]))
        self.compute = self.compute | {uid: dict(row, changed=cmd["at"], _event=event)}
        return dict(id=uid, status=row["status"])

    def catalog(self, cmd):
        """Transactional page and cursor. Never infer a delete from absence."""
        data, who = cmd["data"], cmd["by"]
        stream, cursor = data["stream"], data["revision"]
        coverage = data.get("coverage")
        require(SHA.fullmatch(stream) and cursor == self.revisions.get(stream, 0)
                and isinstance(data["changes"], list) and len(data["changes"]) <= 300
                and (data["changes"] or coverage))
        if coverage:
            require(set(coverage) in ({"generation", "devices", "complete"},
                                      {"generation", "devices", "complete", "inventory"})
                    and type(coverage.get("inventory", False)) is bool
                    and ID.fullmatch(coverage["generation"]) and type(coverage["complete"]) is bool
                    and isinstance(coverage["devices"], list)
                    and coverage["devices"] == sorted(set(coverage["devices"]))
                    and all(SHA.fullmatch(k) for k in coverage["devices"])
                    and stream == sm.digest([self.group, "catalog", who, coverage["generation"]]))
            self.coverage = self.coverage | {stream: dict(coverage, source=who)}
        self.records = self.records.copy()
        self.imported = self.imported.copy()
        for offset, entry in enumerate(data["changes"]):
            key = entry["id"]
            require(SHA.fullmatch(key) and (entry["type"] in BUSINESS or entry["type"] == "service")
                and all(blob(x) for x in entry["files"]) and type(entry["observed"]) is int
                and entry["scope"] in ("studio", "borrowed"))
            old = self.records.get(key)
            # Materialize v1 decisions on every replay, including a cold
            # restore without the original writer. Preserve the original
            # command bytes, signature, row number, and sample revisions.
            # Never mutate 'entry' in the decision being verified.
            if entry["scope"] == "borrowed" and entry["type"] in BUSINESS:
                require(not old or old["source"] == who)
                self.imported.setdefault(key, dict(source=who, slot=self.slot, op=cmd["op"]))
                entry = dict(entry, scope="studio")
            if entry["type"] == "directory":
                import studio_queue_view
                studio_queue_view.validate_directory(self, who, entry, old)
            if entry["type"] == "trash" and "removed" in entry["value"]:
                v = entry["value"]
                require(not old and entry["deleted"] is True and not entry["files"])
                if v["removed"] == "sample":
                    require(ID.fullmatch(v["id"]) and key == sm.digest([self.group, "sample", who, v["id"]]))
                else:
                    require(v["removed"] == "file" and ID.fullmatch(v["generation"]) and SHA.fullmatch(v["sha256"])
                            and key == sm.digest([self.group, "file", who, v["generation"], v["sha256"]]))
            if entry["type"] in ("file", "attachment"):
                require(entry["value"]["file"]["sha256"] not in self.directory.retired, "工作室文件已移除")
            if entry["type"] in ("usage", "correction"):
                import feed_tracker as ft
                from studio_usage import key as event_key
                value = entry["value"]
                run = self.records.get(value["history"])
                require(run and run["type"] == "history" and run["source"] == who and not old)
                if entry["type"] == "usage":
                    require(0 < value["seq"] <= ft.MAX_CHANGES
                            and key == event_key(self.group, value["history"], value["seq"]))
                    ft.Feed.model_validate(value["feed"])
                    ft.Point.model_validate(value["point"])
                else:
                    note = value["event"]
                    require(type(note["revision"]) is int and note["revision"] > 0
                            and re.fullmatch("[a-f0-9]{24}|", note["tag"]))
            if entry["type"] == "template":
                from device_templates import normalize
                value = entry["value"]
                require(not old and set(value) == {"templateId", "version", "definition"}
                        and normalize(value["definition"]) == value["definition"]
                        and value["version"] == sm.digest(value["definition"])
                        and key == sm.digest([self.group, "template", value["templateId"], value["version"]]))
            if entry["type"] == "model":
                value = entry["value"]
                require(not old and len(entry["files"]) == 1 and value["camera"] in self.devices
                        and entry["files"][0]["sha"] == value["version"]
                        and key == sm.digest([self.group, "model", value["camera"], value["version"]]))
            if entry["type"] == "sample":
                import studio_data
                value = entry["value"]
                require(entry["scope"] == "studio" and value["shared"] is True and who == value["originKey"]
                        and key == sm.digest([self.group, "sample", who, value["id"]])
                        and len(entry["files"]) == 1 and entry["files"][0]["sha"] == value["sha256"]
                        and (not old or old["value"]["sha256"] == value["sha256"]
                             and (entry["deleted"] or value["revision"] > old["value"]["revision"])))
                studio_data.validate(dict(items=[studio_data.snapshot(value)], purged={}))
            if old:
                require(old["type"] == entry["type"] and old["scope"] == entry["scope"]
                        and old["revision"] == entry["previous"]
                        and ((old["scope"] == "studio" and key not in self.imported) or who == old["source"]))
                require(not old["deleted"] or entry.get("restore") == old["revision"],
                        "记录已删除，请先核对回收站")
                if old["type"] in ("usage", "correction"):
                    require(False, "用料已入账，请新增更正记录")
                if old["type"] == "history":
                    terminal = {"finished", "failed", "cancelled"}
                    prior, current = old["value"].get("status"), entry["value"].get("status")
                    if prior in terminal and current != prior:
                        require(current in terminal, "不能用过期的运行状态覆盖已完成记录")
                        entry = dict(entry, value=dict(old["value"], status="review",
                                                       conflict=[old["value"], entry["value"]]))
                    require(prior != "review" or entry.get("resolved") is True)
                require(entry["observed"] >= old["observed"])
            else:
                require(entry["previous"] == 0)
            self.records[key] = dict(entry, source=who if not old else old["source"],
                                     author=who, received=cmd["at"], number=old["number"] if old else self.slot*512+offset,
                                     revision=entry["previous"] + 1)
        self.revisions = self.revisions | {stream: cursor + 1}
        return dict(revision=cursor + 1)
