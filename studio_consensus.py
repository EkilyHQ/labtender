"""One durable Paxos instance per studio log position.

There is no lease on a physical action. Membership changes are log entries
requiring a majority of the previous AND the next voter sets. A stalled writer
can be replaced, but its accepted value must be recovered first. This is a
crash/partition fault model for trusted members, not Byzantine consensus.
"""
import asyncio
import secrets
import time

import studio_members as sm
from studio_events import Streams
from studio_plans import COMMAND, Conflict, Index, majority, require

PROMISE = b"studio-promise"
VOTE = b"studio-vote"
MAX_COMMAND = 450 * 1024
RECOVERY_DELAY = 12
NO_QUORUM = "暂时无法安全保存更改。已保留原记录，请稍后核对。"


class Unavailable(Conflict):
    pass


class Preempted(Unavailable):
    """A reachable voter promised another ballot for this position."""


def slot_key(number):
    return f"{number:020d}"


def quorum(voters, next_voters, keys):
    return majority(voters, keys) and majority(next_voters, keys)


def round_number(ballot):
    return (isinstance(ballot, list) and len(ballot) == 2 and type(ballot[0]) is int
            and 0 < ballot[0] < 2**63 and sm.studio.SEAL.fullmatch(ballot[1]))


def valid_position(value):
    return (isinstance(value, list) and len(value) == 2 and type(value[0]) is int and value[0] >= 0
            and isinstance(value[1], str) and bool(sm.studio.SEAL.fullmatch(value[1])))


class Journal:
    """All acceptor operations are synchronous, transactional, and never await."""

    def __init__(self, vault, secret, log, on_commit=None, *, resume=False):
        self.vault, self.secret, self.log = vault, secret, log
        self.me = sm.raw(secret).hex()
        self.on_commit = on_commit
        self.state = Index(log)
        self.restored = 0
        opened = time.monotonic()
        # Independent recovery audits always verify every original signature.
        if resume and not vault.readonly:
            import studio_resume
            studio_resume.open_journal(self)
        else:
            self._authorize()
            self._replay()
        self.replay = dict(reused=self.restored, verified=self.state.slot - self.restored,
                           elapsedMs=round((time.monotonic() - opened) * 1000))
        self.lock = asyncio.Lock()
        self.advanced = asyncio.Event()
        # If the last writer died after collecting accepts, any member can
        # finish its decision. Never reconstruct the writer’s send capability.
        self.accepted_at = 0.0

    def _authorize(self):
        vault, log = self.vault, self.log
        sm.require(vault.group == log.group and self.me == vault.owner
                   and self.me in log.active and not vault.get("system", "revoked"))

    def _replay(self):
        vault, log = self.vault, self.log
        cut = slot_key(self.state.slot) if self.restored else None
        for ident, decision in vault.items("log", after=cut):
            sm.require(ident == slot_key(self.state.slot + 1))
            self.state, _ = self.validate(decision)
        sm.require(self.position() == vault.get("system", "position", [0, log.group]))
        self.high = vault.get("system", "ballot", 0)
        self.events = Streams(self)

    def pending(self):
        return bool(self.vault.get("system", "pending", {}).get("accepted"))

    def blocks_edit_hint(self):
        """UI only. Probes, barriers and recovery still use pending() unconditionally."""
        pending = self.vault.get("system", "pending", {})
        if not pending.get("accepted"):
            return False
        # Normal indexing may take a round trip between accepting and learning.
        # It cannot alter membership, a device profile, a plan or a send permit.
        # An old or restored acceptance must be reconciled first.
        return (not self.accepted_at or time.monotonic() - self.accepted_at >= RECOVERY_DELAY
                or pending["value"]["kind"] not in ("catalog", "domains", "seed", "compute", "annotate", "correct", "pin"))

    def position(self):
        return [self.state.slot, self.state.head]

    def context(self, n):
        return dict(group=self.log.group, slot=self.state.slot + 1, parent=self.state.head,
                    epoch=self.state.epoch, ballot=n)

    def command(self, kind, data, op=None):
        return sm.signed(self.secret, COMMAND, dict(group=self.log.group, by=self.me,
            membership=self.log.version, epoch=self.state.epoch, kind=kind,
            op=op or secrets.token_hex(16), data=data, at=int(time.time())))

    def eligible(self, actor):
        return actor in self.log.active and (self.state.authorized(actor) or
                                             not self.state.joined and actor == self.state.founder)

    def check_round(self, actor, request):
        n = request["ballot"]
        require(not self.vault.unsafe and round_number(n) and n[1] == actor and self.eligible(actor)
                and self.eligible(self.me) and request["position"] == self.position())
        return n

    def promise(self, actor, request):
        n = self.check_round(actor, request)
        require(self.me in self.state.voters)
        with self.vault.decision():
            pending = self.vault.get("system", "pending", {})
            if n < pending.get("promise", [0, ""]):
                return dict(higher=pending["promise"][0])
            pending["promise"] = n
            self.vault.put("system", "pending", pending)
        value = pending.get("value")
        proof = sm.signed(self.secret, PROMISE, dict(**self.context(n), voter=self.me,
            high=pending.get("accepted"), value=sm.digest(value) if value else None))
        return dict(proof=proof, value=value)

    def leader_value(self, n, proofs):
        require(isinstance(proofs, list) and len(proofs) <= 13)
        seen, highest, selected = set(), [0, ""], None
        for proof in proofs:
            voter = proof["voter"]
            require(voter not in seen and voter in self.state.voters)
            sm.verify(voter, PROMISE, proof)
            seen.add(voter)
            require(all(proof[k] == v for k, v in self.context(n).items()))
            if high := proof["high"]:
                require(round_number(high) and high <= n and sm.studio.SEAL.fullmatch(proof["value"]))
                if high > highest:
                    highest, selected = high, proof["value"]
                elif high == highest:
                    require(selected == proof["value"])
        require(majority(self.state.voters, seen))
        return selected

    def accept(self, actor, request):
        n = self.check_round(actor, request)
        cmd, proofs = request["value"], request["proofs"]
        picked = self.leader_value(n, proofs)
        require(len(sm.canonical(cmd)) <= MAX_COMMAND and
                (sm.digest(cmd) == picked if picked else cmd["by"] == actor))
        after, _ = self.state.transition(cmd, self.log, live=not picked)
        require(self.me in self.state.voters or self.me in after.voters)
        with self.vault.decision():
            pending = self.vault.get("system", "pending", {})
            if n < pending.get("promise", [0, ""]):
                return dict(higher=pending["promise"][0])
            require(pending.get("accepted") != n or pending["value"] == cmd)
            self.vault.put("system", "pending", dict(promise=n, accepted=n, value=cmd))
        self.accepted_at = time.monotonic()
        proof = sm.signed(self.secret, VOTE, dict(**self.context(n), voter=self.me, value=sm.digest(cmd)))
        return dict(proof=proof)

    def validate(self, decision):
        n, cmd, proofs = decision["ballot"], decision["value"], decision["votes"]
        require(round_number(n) and isinstance(proofs, list) and len(proofs) <= 13)
        after, result = self.state.transition(cmd, self.log, live=False)
        seen, value = set(), sm.digest(cmd)
        for proof in proofs:
            voter = proof["voter"]
            require(voter not in seen and (voter in self.state.voters or voter in after.voters)
                    and proof["value"] == value
                    and all(proof[k] == v for k, v in self.context(n).items()))
            sm.verify(voter, VOTE, proof)
            seen.add(voter)
        require(quorum(self.state.voters, after.voters, seen))
        return after, result

    def learn(self, decision):
        after, result = self.validate(decision)
        sealed = 0
        with self.vault.decision():
            require(self.vault.get("system", "position", [0, self.log.group]) == self.position())
            self.vault.put("log", slot_key(after.slot), decision)
            self.vault.put("system", "position", [after.slot, after.head])
            # Checkpointed pages are already in the certified log. Move
            # them atomically so neither a cold open nor a new member needs
            # the retired author's storage.
            if decision["value"]["kind"] in ("streams", "pin"):
                sealed = self.events.seal_checkpoint(after, decision["value"]["data"].get("pages", []))
            self.vault.drop("system", "pending")
        self.state = after
        if sealed:
            self.events.project(sealed=sealed)
        self.advanced.set()
        self.advanced = asyncio.Event()
        if self.on_commit:
            self.on_commit(decision["value"])
        return result

    def page(self, position, *, limit=64, batch_bytes=None):
        start, head = position
        require(type(start) is int and 0 <= start <= self.state.slot)
        rows, total = [], 0
        for num in range(start + 1, min(start + 1 + limit, self.state.slot + 1)):
            row = self.vault.get("log", slot_key(num))
            if num == start + 1:
                require(row["votes"][0]["parent"] == head)
            total += len(sm.canonical(row))
            # A single certified decision is atomic. Keep the usual hard
            # limit, but let slow readers persist large decisions one by one.
            if total > MAX_COMMAND + 40000 or (rows and batch_bytes and total > batch_bytes):
                break
            rows.append(row)
        return dict(rows=rows, position=self.position())

    async def repair_next(self, call, peer, position):
        """Deliver at most one existing certificate. No vote is inferred from the reply."""
        if not (valid_position(position) and position[0] < self.state.slot and not self.vault.unsafe
                and self.state.authorized(peer) and self.eligible(peer) and self.eligible(self.me)):
            return False
        try:
            rows = self.page(position, limit=1)["rows"]
        except Conflict:  # a different parent cannot be overwritten
            return False
        if not rows:
            return False
        ack = await call(peer, "commit", dict(position=position, decision=rows[0]), timeout=3)
        return bool(ack and ack.get("position") == self.position())

    def receive(self, actor, method, body):
        if method == "commit":
            require(self.eligible(actor))
            if body["position"] == self.position():
                self.learn(body["decision"])
            return dict(position=self.position())
        if body["position"] != self.position():
            return dict(position=self.position())
        if method == "prepare":
            return self.promise(actor, body)
        require(method == "accept")
        return self.accept(actor, body)

    def outcome(self, op, kind, data):
        if op in self.state.operations:
            stamp, result = self.state.operations[op]
            require(stamp == sm.digest([self.me, kind, data]), "请求编号已用于另一项操作")
            return result

    def new_ballot(self):
        pending = self.vault.get("system", "pending", {})
        self.high = max(self.high, pending.get("promise", [0])[0]) + 1
        with self.vault.decision():
            self.vault.put("system", "ballot", self.high)
        return [self.high, self.me]

    async def collect(self, call, method, body, old, new):
        async def one(peer):
            if peer == self.me:
                return peer, self.receive(self.me, method, body)
            try:
                reply = await call(peer, method, body)
                if (reply and "position" in reply and self.position() == body["position"]
                        and await self.repair_next(call, peer, reply["position"])
                        and self.position() == body["position"]):
                    # The previous writer lost its final broadcast. Request
                    # an actual vote at this position, on the original ballot.
                    reply = await call(peer, method, body)
                return peer, reply
            except (OSError, TimeoutError, Conflict):
                return peer, None

        tasks = [asyncio.create_task(one(k)) for k in set(old + new) if k in self.log.active]
        replies = {}
        preempted = set()
        newer = []
        try:
            for done in asyncio.as_completed(tasks):
                peer, reply = await done
                if reply and "proof" in reply:
                    require(peer == reply["proof"]["voter"])
                    replies[peer] = reply
                    if quorum(old, new, replies):
                        return replies
                elif reply and "higher" in reply:
                    require(type(reply["higher"]) is int and body["ballot"][0] <= reply["higher"] < 2**63-1)
                    preempted.add(peer)
                    self.high = max(self.high, reply["higher"])
                elif reply and valid_position(reply.get("position")) and reply["position"][0] > body["position"][0]:
                    newer.append((reply["position"][0], peer))
            # A background update can reach both other voters while we are
            # disconnected. A position hint is never a vote. Learn only a
            # page of independently certified decisions, then let propose()
            # recheck the original operation against the new state.
            for _, peer in sorted(newer, reverse=True):
                if self.position() != body["position"]:
                    break
                page = await call(peer, "page", dict(position=self.position()))
                if page and self.position() == body["position"]:
                    for decision in page["rows"]:
                        self.learn(decision)
                        if not self.eligible(self.me):
                            break
            if preempted and quorum(old, new, replies.keys() | preempted):
                raise Preempted(NO_QUORUM)
            raise Unavailable(NO_QUORUM)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def recover(self, call, broadcast):
        if (not self.lock.locked() and self.me in self.state.voters and self.pending()
                and (not self.accepted_at or time.monotonic() - self.accepted_at >= RECOVERY_DELAY)):
            await self.propose(call, broadcast, None, None)

    async def propose(self, call, broadcast, kind, data, *, op=None, idle=None):
        # An opportunistic pin gets at most one round. Never queue it behind
        # another writer, recover somebody else's request or retry a lost race.
        if idle is not None:
            require(kind == "pin")
            if self.lock.locked() or self.pending() or not idle():
                return
        op = op or secrets.token_hex(16)
        original, epoch = self.log, self.state.epoch
        async with self.lock:
            for _ in range(1 if idle is not None else 4):
                if idle is not None and (not idle() or self.pending()):
                    return
                require(self.log is original and self.eligible(self.me), "共享权限已变化，请重新核对")
                result = self.outcome(op, kind, data)
                if result is not None:
                    return result
                state = self.state
                require(state.epoch == epoch, "共享授权已变化，请重新核对")
                if kind is not None:
                    cmd = self.command(kind, data, op)
                    require(len(sm.canonical(cmd)) <= MAX_COMMAND, "单次更改过大，请分批核对")
                    state.transition(cmd, self.log, live=True)
                elif not self.pending():
                    return
                position, n = self.position(), self.new_ballot()
                started = time.monotonic()
                request = dict(position=position, ballot=n)
                old = state.voters
                try:
                    replies = await self.collect(call, "prepare", request, old, old)
                    if state is not self.state:
                        continue
                    require(self.log is original)
                    promises = [v["proof"] for v in replies.values()]
                    picked = self.leader_value(n, promises)
                    if idle is not None and (picked or not idle()):
                        return
                    if picked:
                        cmd = next(v["value"] for v in replies.values() if v["proof"]["value"] == picked)
                        require(sm.digest(cmd) == picked)
                    elif kind is None:
                        return
                    after, _ = state.transition(cmd, self.log, live=not picked)
                    request.update(value=cmd, proofs=promises)
                    votes = await self.collect(call, "accept", request, old, after.voters)
                except Unavailable as exc:
                    if idle is not None and not self.pending() and not idle():
                        return
                    if state is not self.state:
                        continue
                    if isinstance(exc, Preempted) and idle is None:
                        # Equal counters are ordered by the author's identity.
                        # Let the winning writer finish, including over a slow
                        # link. A certificate wakes us early. The next round
                        # revalidates the same operation, never a device send.
                        delay = min(2.5, max(0.18, 2 * (time.monotonic() - started)))
                        try:
                            await asyncio.wait_for(self.advanced.wait(), delay + secrets.randbelow(100)/1000)
                        except TimeoutError:
                            pass
                        continue
                    raise
                if state is not self.state:
                    continue
                require(self.log is original)
                decision = dict(ballot=n, value=cmd, votes=[v["proof"] for v in votes.values()])
                result = self.learn(decision)
                if idle is not None:
                    # Delivery to a slow minority must not own the writer lock.
                    break
                await broadcast(dict(position=position, decision=decision))
                if kind is None:
                    return
                if cmd["op"] == op:
                    return self.outcome(op, kind, data)
                # A prior writer crashed after accept. Publish its decision
                # first, then revalidate our own expected revision from scratch.
            else:
                raise Unavailable(NO_QUORUM)
        await broadcast(dict(position=position, decision=decision))
        return result
