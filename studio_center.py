"""Studio services. Local management and encrypted member traffic are disjoint."""
import asyncio
import contextlib
import json
import logging
import sqlite3
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, Request, Response

import mesh
import studio_events as events
import studio_members as sm
import studio_store as store
from studio_council import Council
from studio_devices import Devices
from studio_content import Content
from studio_tasks import Tasks
from studio_catalog import Catalog
from studio_compute import Work
from studio_consensus import Journal, Unavailable, NO_QUORUM, valid_position
from studio_plans import Conflict, SCOPE, check_consent, enrollment, majority, require

ERRORS = sm.INVALID + (OSError, sqlite3.Error, InvalidTag, IndexError, StopIteration, HTTPException)
OFF = "请先在工作室设置中确认共享范围"
INVALID = "内容或授权已变化，请重新核对"
DEGRADED = "本机副本需要核对，已暂停写入和接管"
# Only idempotent reads may have overlapping requests. Never duplicate a
# vote, grant, file staging write, device operation or an enrollment intent.
READS = frozenset({"offer", "page", "probe", "inventory", "read", "scan", "profile", "find-devices", "data-page"})


class Center:
    def __init__(self, room, home, config, printers, history, reprints, lock, recovery):
        self.room, self.home = room, Path(home)
        self.config, self.printers = config, printers
        self.reprints, self.history, self.lock = reprints, history, lock
        self.root = self.home / "studio"
        self.journal = self.channel = self.consent = None
        self.problem = ""
        self.wake = asyncio.Event()
        self.offers, self.progress = {}, {}
        self.catalog_formats = {}
        self.capabilities = {}
        self.preferred_rpc = {}
        self.slow_rpc = {}
        self.vote_paths = {}
        self.maintenance = asyncio.Lock()
        self.running = {}
        self.deferred = set()
        self.channels = asyncio.Semaphore(8)
        self.last_majority = 0
        self.last_full = 0
        self.discovery = None
        self.placement = Council(self)
        self.devices = Devices(self, recovery)
        self.content = Content(self)
        self.tasks = Tasks(self)
        history.studio_tasks = self.tasks
        reprints.studio = self.tasks
        self.catalog = Catalog(self)
        self.work = Work(self)
        self.services = [self.devices, self.tasks, self.work, self.catalog, self.content]
        self.refresh()

    @property
    def me(self):
        return self.channel.me if self.channel else None

    @property
    def log(self):
        return self.journal.log if self.journal else None

    @property
    def state(self):
        return self.journal.events.project() if self.journal else None

    @property
    def vault(self):
        return self.journal.vault if self.journal else None

    def ready(self):
        return bool(self.journal and self.channel and not self.problem
                    and self.room.workspace.log is self.log and self.me in self.log.active
                    and self.state.authorized(self.me) and not self.vault.unsafe and not self.vault.get("system", "revoked"))

    def sharing(self):
        return dict(scope=SCOPE, enabled=bool(self.consent), ready=self.ready(), problem=self.problem,
                    rotation=sum(1 for d in self.state.devices.values() if d["rotate"]) if self.ready() else 0)

    def disconnect(self, revoke=False):
        self.placement.reset()
        self.preferred_rpc.clear()
        self.slow_rpc.clear()
        self.vote_paths.clear()
        if self.discovery:
            self.discovery.clear()
        self.deferred.clear()
        for worker in self.running.values():
            if not worker.done() and worker is not asyncio.current_task():
                worker.cancel()
        for service in self.services:
            service.stop()
        if self.vault:
            if revoke:
                self.vault.revoke()
            else:
                self.vault.close()
        self.journal = self.channel = self.consent = None
        self.offers.clear()
        self.catalog_formats.clear()
        self.capabilities.clear()
        self.progress.clear()
        self.last_majority = self.last_full = 0

    def refresh(self):
        """Called immediately after a verified membership or identity change."""
        if self.discovery:
            self.discovery.clear()
        log, key = self.room.workspace.log, self.room.key
        self.wake.set()
        try:
            self.problem = ""
            if self.channel and (not key or not log or self.log.group != log.group
                                 or self.me not in log.active or sm.raw(key).hex() != log.active[self.me]["key"]):
                self.disconnect(revoke=True)
            if not log or not key or self.room.workspace.invalid:
                return
            me = sm.raw(sm.signer(key)).hex()
            if me not in log.active:
                # A crash may have persisted the membership removal before
                # the borrowed local projections could be purged.
                if (self.root / log.group / (me + ".sqlite3")).is_file():
                    old = store.Store(self.home, key, log.group)
                    try:
                        if not old.get("system", "revoked"):
                            old.revoke()
                    finally:
                        old.close()
                return
            if self.journal and self.log is log:
                return
            path = self.root / log.group / (me + ".consent")
            if not path.is_file():
                return
            consent = json.loads(path.read_bytes())
            require(check_consent(consent, log) == me)
            # A returning voter must never bootstrap an empty log under
            # a previously approved identity, even when both files vanished.
            require(path.with_suffix(".sqlite3").is_file() and path.with_suffix(".floor").is_file())
            channel = store.Channel(key, log)
            if self.journal:
                self.journal.log = log
            else:
                vault = store.Store(self.home, key, log.group)
                try:
                    self.journal = Journal(vault, channel.signer, log, self.committed)
                except BaseException:
                    vault.close()
                    raise
            self.channel, self.consent = channel, consent
            self.capabilities = {me: events.capability(channel.signer, consent)}
            self.placement.reset()
            self.vote_paths.clear()
            self.last_majority = 0
            self.progress.clear()
            self.offers = {k: c for k, c in self.offers.items() if k in log.active}
            self.catalog_formats = {k: v for k, v in self.catalog_formats.items() if k in log.active}
            self.offers[me] = consent
            for service in self.services:
                service.changed()
        except ERRORS:
            self.problem = DEGRADED

    def enable(self):
        log = self.room.workspace.log
        require(log and self.room.key and not self.room.workspace.invalid, OFF)
        consent = enrollment(sm.signer(self.room.key), log)
        path = self.root / log.group / (consent["who"] + ".consent")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            # Materialize durable state before publishing the approval.
            vault = store.Store(self.home, self.room.key, log.group)
            vault.close()
        self.room.persist(path, consent)
        self.refresh()
        require(self.channel and not self.problem, DEGRADED)

    async def membership(self, data):
        action = data.get("action")
        scope = data.pop("share", None)
        if scope is not None and (scope != SCOPE or action not in ("create", "join", "share")):
            raise HTTPException(400, "请核对共享范围")
        try:
            if action == "share":
                log = self.room.workspace.log
                card = self.room.workspace.card()
                require(scope and log and data.get("group") == log.group
                        and data.get("version") == log.version and card
                        and data.get("fingerprint") == sm.fingerprint(card), INVALID)
                result = dict(ok=True)
            else:
                if action == "remove" and self.ready():
                    target = next((k for k, c in self.log.active.items() if c["node"] == data.get("node")), None)
                    require(target and target != self.me and sm.fingerprint(self.log.active[target]) ==
                            data.get("fingerprint") and self.log.group == data.get("group")
                            and self.log.version == data.get("version"), INVALID)
                    if self.state.authorized(target):
                        await self.revoke(target)
                result = self.room.workspace.change(data)
            if scope:
                self.enable()
                if self.state.founder == self.me and not self.state.joined:
                    await self.submit("admit", self.consent)
            return result
        except Conflict as exc:
            raise HTTPException(409, str(exc)) from None
        except HTTPException:
            raise
        except ERRORS:
            raise HTTPException(409, INVALID) from None

    def committed(self, cmd):
        if self.me in self.state.banned:
            self.disconnect(revoke=True)
            return
        for service in self.services:
            service.committed(cmd)
        self.wake.set()

    def peer(self, who):
        if not self.channel or who not in self.log.active or who == self.me or who in self.state.banned:
            return
        card = self.log.active[who]
        pk = self.room.compute_member(card["node"])
        if pk and self.room.links[pk]["key"] == card["key"]:
            return pk

    def vote_continuation(self, pk, purpose, value):
        """A just-authenticated direct response can finish this ballot only.

        This is a transport hint, never a vote or a dashboard heartbeat.
        Match the exact peer, ballot, log position and next protocol phase.
        """
        path = self.vote_paths.get(pk)
        if not path or self.problem or not self.channel:
            return
        until, channel, link, here, peer, who, phase, position, ballot = path
        if not (time.monotonic() < until and channel is self.channel and self.peer(who) == pk
                and self.room.trusted(pk) and self.room.links.get(pk) is link
                and self.room.here == here and self.room.visible.get(pk) == peer):
            self.vote_paths.pop(pk, None)
            return
        if (purpose == phase and value.get("position") == position and
                (value if phase == "accept" else value["decision"]).get("ballot") == ballot):
            return path

    async def call(self, who, purpose, value, timeout=5):
        channel, pk = self.channel, self.peer(who)
        if not pk or self.problem:
            return
        target = self.room.replica_target(pk)
        continuation = self.vote_continuation(pk, purpose, value) if purpose in ("accept", "commit") else None
        if not target and not continuation:
            return

        async def request(route):
            packet, nonce = channel.packet(who, purpose, value)
            link, here, peer = self.room.links.get(pk), self.room.here, self.room.visible.get(pk)
            options = dict(continuation=continuation) if continuation and route == pk else {}
            try:
                raw = await self.room.file_request(route, store.RPC, store.LIMIT, body=packet, **options)
            except HTTPException as exc:
                if exc.status_code in (401, 403):
                    self.vote_paths.pop(pk, None)
                raise
            if channel is self.channel and self.peer(who) == pk and self.room.workspace.log is self.log:
                result = channel.open(who, raw, reply=nonce, purpose=purpose)[1]
                if (route == pk and purpose in ("prepare", "accept") and isinstance(result, dict)
                        and result.get("proof", {}).get("voter") == who and self.room.trusted(pk)
                        and self.room.links.get(pk) is link and self.room.here == here and self.room.visible.get(pk) == peer):
                    self.vote_paths[pk] = (time.monotonic()+5, channel, link, here, peer, who,
                                           "accept" if purpose == "prepare" else "commit",
                                           value["position"], value["ballot"])
                if route != pk:
                    self.preferred_rpc[who] = route, time.monotonic() + 15
                elif purpose in ("offer", "probe"):
                    self.preferred_rpc.pop(who, None)
                    self.slow_rpc.pop(pk, None)
                return result

        running = []
        try:
            async with asyncio.timeout(timeout):
                preferred, until = self.preferred_rpc.get(who, (None, 0))
                prefer_relay = (preferred and until > time.monotonic() and purpose not in ("offer", "probe")
                                and self.room.rpc_relay(pk) == preferred)
                if purpose not in READS or not self.room.connected(pk):
                    return await request(preferred if prefer_relay else target or pk)
                # A streaming overview may be healthy while a new connection
                # to that member stalls. Keep the passive subscription alive.
                first = asyncio.create_task(request(preferred if prefer_relay else pk))
                running.append(first)
                done, _ = await asyncio.wait(running, timeout=min(0.8, timeout / 3))
                if done and not isinstance(first.exception(), mesh.RpcInterrupted):
                    return first.result()
                if self.channel is not channel or self.peer(who) != pk or not self.room.connected(pk):
                    return await first
                if prefer_relay:
                    self.preferred_rpc.pop(who, None)
                    route = pk
                else:
                    self.slow_rpc[pk] = time.monotonic() + 15
                    route = self.room.rpc_relay(pk)
                if not route:
                    return await first
                running.append(asyncio.create_task(request(route)))
                for completed in asyncio.as_completed(running):
                    try:
                        result = await completed
                    except mesh.RpcInterrupted:
                        continue
                    else:
                        if result is not None:
                            return result
        except ERRORS:
            return
        finally:
            for task in running:
                if not task.done():
                    task.cancel()
            if running:
                await asyncio.gather(*running, return_exceptions=True)

    async def exchange(self, request):
        try:
            valid = request.scope.get(mesh.TUNNEL)
            pk = request.scope.get(mesh.CALLER)
            channel = self.channel
            require(channel and not self.problem and pk and valid and valid()
                    and not request.scope.get("labtender.mcp") and not request.scope.get("labtender.shortcut")
                    and self.room.workspace.log is self.log)
            who = next(k for k in self.log.active if self.peer(k) == pk)
            purpose, body, nonce = channel.open(who, await request.body())
            result = await self.receive(who, purpose, body)
            require(channel is self.channel and self.peer(who) == pk and valid())
            data, _ = channel.packet(who, purpose, result, reply=nonce)
            return Response(data, media_type="application/json", headers={"Cache-Control": "no-store"})
        except ERRORS:
            # Never echo an untrusted payload, private fields or a raw exception.
            return Response(status_code=403)

    async def receive(self, who, method, body):
        if method == "offer":
            require(check_consent(body, self.log) == who)
            if who not in self.offers:
                self.wake.set()
            self.offers[who] = body
            admitted = self.ready() and self.state.authorized(who)
            return dict(consent=self.consent, position=self.journal.position() if admitted else None,
                        supports=self.capabilities.get(self.me),
                        frontier=self.journal.events.frontier() if admitted and self.state.streams else {},
                        index=self.journal.events.digest() if admitted else None,
                        catalogFormat=2, placement=self.placement.local() if admitted else None)
        require(self.ready() and self.state.authorized(who))
        if method == "page":
            return self.journal.page(body["position"])
        if method in ("prepare", "accept", "commit"):
            return self.journal.receive(who, method, body)
        if method == "probe":
            require(self.me in self.state.voters and not self.journal.pending())
            return dict(position=self.journal.position(), epoch=self.state.epoch)
        require(self.clean())
        if method in ("data-page", "data-push"):
            require(self.state.streams)
            if method == "data-page":
                return dict(pages=self.journal.events.missing(body))
            require(all(page["by"] == who for page in body["pages"]))
            self.journal.events.ingest(body["pages"])
            return dict(frontier=self.journal.events.frontier())
        if self.discovery and method in self.discovery.methods:
            return await self.discovery.receive(who, method, body)
        for service in self.services:
            if method in service.methods:
                return await service.receive(who, method, body)
        raise Conflict(INVALID)

    def clean(self):
        return self.ready() and self.state.active(self.log) == set(self.state.joined) - self.state.banned

    def can_edit(self):
        """Display hint only. A new proposal or a fresh barrier is still mandatory."""
        if not self.clean() or self.room.paused or self.journal.blocks_edit_hint():
            return False
        voters = set(self.state.voters)
        if majority(voters, {self.me}):
            return True
        if not self.last_majority or time.monotonic() - self.last_majority >= 15:
            return False
        live = {k for k in voters - {self.me} if (pk := self.peer(k)) and self.room.replica_target(pk)}
        return majority(voters, live | {self.me})

    async def barrier(self):
        """Fresh majority read. No reusable authorization on a cached route."""
        require(self.clean(), INVALID)
        channel = self.channel
        journal, state = self.journal, self.state
        position = journal.position()
        async def verify(peer):
            res = await self.call(peer, "probe", {}, timeout=3)
            return peer if (res and res.get("position") == position and res.get("epoch") == state.epoch) else None
        voters = set(state.voters)
        verified = set() if self.journal.pending() else {self.me} & voters
        tasks = [asyncio.create_task(verify(k)) for k in voters - verified]
        try:
            for done in asyncio.as_completed(tasks):
                if peer := await done:
                    verified.add(peer)
                if majority(voters, verified):
                    break
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.channel is not channel or journal.position() != position or not majority(voters, verified):
            raise Unavailable(NO_QUORUM)
        self.last_majority = time.monotonic()
        return self.state

    async def broadcast(self, message):
        if self.ready():
            peers = self.state.active(self.log) - {self.me}
            await asyncio.gather(*(self.call(k, "commit", message, timeout=2) for k in peers))

    async def checkpoint(self):
        """Capture only a finite prefix. New telemetry cannot starve an edit."""
        journal = self.journal
        frontier = journal.events.frontier()
        while journal is self.journal:
            batch = events.page(d for d in journal.events.sorted if d["seq"] <= frontier.get(d["by"], 0))
            if not batch:
                return
            await journal.propose(self.call, self.broadcast, "pin", dict(pages=batch))
            require(journal is self.journal and self.ready())
            journal.events.project()

    async def publish(self, kind, data, op):
        journal = self.journal
        doc, result = journal.events.append(kind, data, op)
        # An unreachable member owes no acknowledgement. Pull repair is
        # authoritative even if this low-latency notification is lost.
        peers = self.state.active(self.log) - {self.me}
        await asyncio.gather(*(self.call(k, "data-push", dict(pages=[doc]), timeout=.35) for k in peers))
        require(self.journal is journal and self.ready(), INVALID)
        return result

    async def submit(self, kind, data, *, op=None):
        require(self.journal and not self.problem and self.room.workspace.log is self.log, OFF)
        require(kind in ("admit", "revoke") or self.clean(), INVALID)
        archives = kind == "migrate" and any(plan.get("archives") for plan in data.get("plans", [data]))
        if (archives or
                (kind == "annotate" and data.get("source") in self.state.banned)):
            require(not any(self.catalog_formats.get(key) == 1 for key in self.state.active(self.log)),
                    "请先完成工作室成员升级，再修改已移出主机留下的记录")
        journal = self.journal
        if self.state.streams:
            if kind in events.KINDS:
                return await self.publish(kind, data, op)
            if (archives or kind in ("correct", "annotate", "revoke") or
                    kind == "organize" and data["body"]["action"] in ("empty", "purge", "trash")):
                await self.checkpoint()
        result = await journal.propose(self.call, self.broadcast, kind, data, op=op)
        require(self.journal is journal and self.ready(), INVALID)
        self.last_majority = time.monotonic()
        return result

    def council(self, excluded=None):
        return self.placement.initial(excluded)

    async def revoke(self, key):
        await self.submit("revoke", dict(target=key, voters=self.council(key)))

    async def catch_up(self, who, target):
        journal = self.journal
        while journal is self.journal and target[0] > journal.state.slot:
            position = journal.position()
            result = await self.call(who, "page", dict(position=position), timeout=12)
            if not result or not result.get("rows") or journal is not self.journal:
                break
            if journal.position() != position:
                continue
            for decision in result["rows"]:
                journal.learn(decision)
                if self.journal is not journal:
                    return
            target = result["position"]
            await asyncio.sleep(0)

    async def sync(self):
        if self.problem or not self.channel or self.room.paused:
            return
        channel = self.channel
        surveys, frontiers, indexes = {}, {}, {}
        async def hello(who):
            start = time.monotonic()
            result = await self.call(who, "offer", self.consent, timeout=3)
            if result and self.channel is channel and check_consent(result["consent"], self.log) == who:
                self.offers[who] = result["consent"]
                # Capability is carried inside the authenticated reply. It
                # never grants membership, a vote or a device permission.
                self.catalog_formats[who] = 2 if result.get("catalogFormat") == 2 else 1
                if proof := result.get("supports"):
                    events.check_capability(who, result["consent"], proof)
                    self.capabilities[who] = proof
                else:
                    self.capabilities.pop(who, None)
                frontiers[who] = result.get("frontier", {})
                indexes[who] = result.get("index")
                position = result.get("position")
                if not valid_position(position):
                    return
                surveys[who] = result.get("placement"), time.monotonic() - start
                # Repair a lost final broadcast even if the peer hasn't
                # started its own pull yet. Large gaps use normal paged pulls.
                if (self.clean() and await self.journal.repair_next(self.call, who, position)
                        and self.channel is channel):
                    position = self.journal.position()
                return who, position

        replies = await asyncio.gather(*(hello(w) for w in self.log.active if self.peer(w)))
        if self.channel is not channel:
            return
        heads = {k: p for response in replies if response for k, p in [response] if p}
        for who, position in sorted(heads.items(), key=lambda t: -t[1][0]):
            if self.channel is not channel:
                return
            if self.state.slot < position[0]:
                await self.catch_up(who, position)
        if self.channel is not channel:
            return
        if self.journal.eligible(self.me):
            await self.journal.recover(self.call, self.broadcast)
            if self.channel is not channel:
                return
        if not self.state.joined and self.me == self.state.founder:
            await self.submit("admit", self.consent)
        if not self.ready():
            return
        self.placement.observe(surveys, heads, time.monotonic(), indexes)
        # Prefer one sponsor for routine housekeeping. This preference never
        # counts as a vote. Any remaining member can still propose a change.
        peers = self.state.active(self.log)
        sponsor = next((k for k in self.state.joined if k in peers and
                        (k == self.me or heads.get(k) == self.journal.position())), None)
        if sponsor == self.me:
            for key in set(self.state.joined) - self.state.banned - set(self.log.active):
                await self.revoke(key)
            for who, consent in list(self.offers.items()):
                if who in self.log.active and who not in self.state.joined and who not in self.state.banned:
                    if self.state.streams and who not in self.capabilities:
                        continue
                    data = dict(consent=consent, supports=self.capabilities[who]) if self.state.streams else consent
                    # A reconnect and the background survey can observe the
                    # same enrollment. Reuse only this exact signed consent.
                    op = sm.digest([self.log.group, self.me, "admit", data])[:32]
                    try:
                        await self.submit("admit", data, op=op)
                    except Conflict:
                        if (self.channel is not channel or not self.ready() or who not in self.log.active
                                or not self.state.authorized(who) or self.state.joined[who] != consent):
                            raise
            target = self.council()
            if target == self.state.voters and self.state.streams:
                target = self.placement.replacement(time.monotonic()) or target
            if target != self.state.voters and all(
                    k == self.me or heads.get(k) == self.journal.position() for k in set(target) - set(self.state.voters)):
                await self.submit("council", dict(voters=target))
                self.placement.choice = None
            active = self.state.active(self.log)
            if (not self.state.streams and self.clean() and active == set(self.log.active)
                    and active <= self.capabilities.keys() and len(self.state.voters) >= min(len(active), 3)):
                await self.submit("streams", {k: self.capabilities[k] for k in active})
        if not self.clean():
            return
        self.progress = {k: p[0] for k, p in heads.items() if k in self.state.active(self.log)}
        matched = {k for k, p in heads.items() if p == self.journal.position()}
        if majority(self.state.voters, matched | {self.me}) and not self.journal.pending():
            self.last_majority = time.monotonic()
        if self.state.streams:
            await self.repair_data(channel, frontiers)

    async def repair_data(self, channel, frontiers):
        """Ask any authorized replica, not only the producer, for missing data."""
        for who, frontier in frontiers.items():
            if self.channel is not channel or not self.clean():
                return
            if not isinstance(frontier, dict) or not self.state.authorized(who):
                continue
            for _ in range(4):
                local = self.journal.events.frontier()
                if not any(type(n) is int and n > local.get(k, 0) for k, n in frontier.items()):
                    break
                answer = await self.call(who, "data-page", local, timeout=3)
                if not answer or not answer.get("pages") or self.channel is not channel or not self.clean():
                    break
                try:
                    self.journal.events.ingest(answer["pages"], witness=who)
                except sm.INVALID:
                    # Out-of-order control page, sender change, or a damaged
                    # response. The next source may have a complete prefix.
                    break

    def reconnected(self):
        self.devices.quorum_restored()
        self.content.reconnected()
        self.wake.set()

    async def service_tick(self, service, channel):
        name = type(service).__name__
        if channel is not self.channel or not self.clean():
            return
        try:
            await service.tick()
        except (Conflict, HTTPException, TimeoutError):
            if self.channel is channel:
                self.deferred.add(name)
        except Exception as exc:
            # Nothing private, including a filename or address, enters logs.
            # Other workers remain available if one local store is damaged.
            if self.channel is channel and name not in self.deferred:
                logging.warning("Studio %s deferred (%s)", name, type(exc).__name__)
                self.deferred.add(name)
        else:
            if self.channel is channel:
                self.deferred.discard(name)

    async def tick(self, *, background=False):
        async with self.maintenance:
            try:
                await self.sync()
                self.deferred.discard("Membership")
            except (Conflict, HTTPException, TimeoutError):
                self.deferred.add("Membership")
            except ERRORS as exc:
                if "Membership" not in self.deferred:
                    logging.warning("Studio membership deferred (%s)", type(exc).__name__)
                self.deferred.add("Membership")
            if not self.clean() or self.room.paused:
                return
            channel = self.channel
            for service in self.services:
                running = self.running.get(service)
                if running and not running.done():
                    continue
                if background:
                    self.running[service] = asyncio.create_task(self.service_tick(service, channel))
                else:
                    await self.service_tick(service, channel)

    async def run(self):
        try:
            while True:
                self.wake.clear()
                await self.tick(background=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), 5 if self.channel else 60)
                await asyncio.sleep(0.15)
        finally:
            for worker in self.running.values():
                worker.cancel()
            await asyncio.gather(*self.running.values(), return_exceptions=True)
            self.running.clear()
            self.disconnect()

    def diagnostics(self):
        out = self.sharing()
        out["deferred"] = sorted(self.deferred)
        # Enrollment is not a quorum. Expose no other member's data or
        # inferred reachability while waiting for the first signed decisions.
        if self.channel and self.journal and not self.problem and self.room.workspace.log is self.log:
            stage = ("initializing" if not self.state.joined and self.me == self.state.founder else
                     "awaiting-admission" if not self.ready() else
                     "single-voter" if len(self.state.voters) == 1 else
                     "two-voters" if len(self.state.voters) == 2 else "replicated")
            count = len(self.state.voters)
            out["continuity"] = dict(stage=stage, voterLossBudget=(count - (count // 2 + 1)
                                     if self.ready() else 0))
        if not self.ready():
            return out
        state = self.state
        voters = set(state.voters)
        out.update(revision=state.slot, epoch=state.epoch, majority=len(voters)//2+1,
                   localWrites=bool(state.streams and self.clean()),
                   placement=self.placement.status(),
                   version=self.log.version, domainRevision=state.domain_revision,
                   local=self.log.active[self.me]["node"],
                   quorumObserved=self.can_edit(),
                   members=[dict(**sm.summary(card), voter=who in voters, authorized=state.authorized(who),
                                 domain=state.domains.get(who, ""),
                                 caughtUp=who == self.me or who in self.placement.current,
                                 revision=state.slot if who == self.me else self.progress.get(who))
                            for who, card in self.log.active.items()],
                   devices=len(state.devices), tasks=len(state.tasks))
        for service in self.services:
            out.update(service.diagnostics())
        return out

    @staticmethod
    def local(request):
        if (mesh.TUNNEL in request.scope or request.scope.get("labtender.mcp")
                or (request.client.host != "127.0.0.1" and not request.scope.get("labtender.remote"))):
            raise HTTPException(403)

    def install(self, admin):
        @admin.post(store.RPC)
        async def exchange(request: Request):
            return await self.exchange(request)

        @admin.get("/manage/studio/health")
        async def health(request: Request):
            self.local(request)
            return self.diagnostics()

        @admin.post("/manage/studio/domains")
        async def domains(request: Request):
            self.local(request)
            data = await mesh.settings_body(request, limit=16384)
            try:
                require(self.ready() and self.state.epoch == data["epoch"] and self.log.version == data["version"])
                nodes = {self.log.active[k]["node"]: k for k in self.state.active(self.log)}
                require(isinstance(data["domains"], dict) and set(data["domains"]) == set(nodes))
                return await self.submit("domains", dict(revision=data["revision"],
                    domains={nodes[k]: v for k, v in data["domains"].items()}))
            except Conflict as exc:
                raise HTTPException(409, str(exc)) from None
            except ERRORS:
                raise HTTPException(400, INVALID) from None

        @admin.post("/manage/studio/voters")
        async def voters(request: Request):
            self.local(request)
            data = await mesh.settings_body(request)
            try:
                require(self.ready() and self.state.epoch == data["epoch"] and self.log.version == data["version"])
                if data.get("automatic") is True:
                    require(self.clean() and set(data) == {"automatic", "epoch", "version"})
                    if self.state.automatic:
                        return dict(slot=self.state.slot)
                    return await self.submit("council", dict(voters=self.state.voters, automatic=True))
                nodes = data["nodes"]
                voters = sorted(k for k, c in self.log.active.items() if c["node"] in nodes)
                require(len(voters) == len(nodes) == min(3, len(self.state.active(self.log))))
                return await self.submit("council", dict(voters=voters, automatic=False))
            except Conflict as exc:
                raise HTTPException(409, str(exc)) from None
            except ERRORS:
                raise HTTPException(400, INVALID) from None
        for service in self.services:
            service.install(admin)
