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
import mesh_http
import studio_events as events
import studio_members as sm
import studio_store as store
from studio_council import Council
from studio_recovery import Recovery, Survey
from studio_checkpoint import Checkpoints, foreground
from studio_devices import Devices
from studio_content import Content
from studio_tasks import Tasks
from studio_catalog import Catalog
from studio_compute import Work
from studio_consensus import Journal, Unavailable, NO_QUORUM, valid_position
from studio_plans import (Conflict, SCOPE, RETIRE, RETIRE_CHECK, check_consent, enrollment,
                          majority, require, retirement, verify_retirement)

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
        self.log_sources = {}
        self.deferred = set()
        self.channels = asyncio.Semaphore(8)
        self.last_majority = 0
        self.recovery = Recovery(self, ERRORS)
        self.last_full = 0
        self.discovery = None
        self.placement = Council(self)
        self.checkpoints = Checkpoints(self)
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

    def library_scope(self):
        """A tab-local continuity hint. It grants no access to a file or a host."""
        if self.ready():
            return sm.digest(["library", self.log.group, self.me, self.consent])

    def disconnect(self, revoke=False):
        self.placement.reset()
        self.checkpoints = Checkpoints(self)
        self.preferred_rpc.clear()
        self.slow_rpc.clear()
        self.log_sources.clear()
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
        self.recovery.reset()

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
                    self.journal = Journal(vault, channel.signer, log, self.committed, resume=True)
                except BaseException:
                    vault.close()
                    raise
            self.channel, self.consent = channel, consent
            self.checkpoints = Checkpoints(self)
            self.capabilities = {me: events.capability(channel.signer, consent)}
            self.placement.reset()
            self.vote_paths.clear()
            self.last_majority = 0
            self.recovery.reset()
            self.progress.clear()
            self.offers = {k: c for k, c in self.offers.items() if k in log.active}
            self.catalog_formats.clear()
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

    def overview_voter(self, pk):
        """Only an authorized pair that could prove a majority on its own."""
        if (not self.clean() or self.room.paused or self.journal.pending()
                or self.me not in self.state.voters or self.room.links.get(pk, {}).get("snapshotDenied")):
            return
        for who in self.state.voters:
            if (who != self.me and self.peer(who) == pk and self.state.authorized(who)
                    and majority(self.state.voters, {self.me, who})):
                return who

    def opening_survey(self, pk):
        # The overview stamp supplies a fresh challenge. Do not combine
        # responses from unrelated feeds, or treat a cached frame as a vote.
        try:
            if not self.recovery.confirmed() and (who := self.overview_voter(pk)):
                return Survey(self), who
        except ERRORS:
            pass

    def overview_reply(self, pk, stamp):
        try:
            if who := self.overview_voter(pk):
                value = dict(position=self.journal.position(), epoch=self.state.epoch)
                raw, _ = self.channel.packet(who, "overview-position", value, reply=stamp)
                return store.encode(raw)
        except ERRORS:
            pass

    def observe_opening(self, survey, pk, link, stamp, encoded):
        # This hint can shorten the first displayed recovery by one RTT.
        # Every operation still runs its normal barrier and consensus checks.
        if not encoded or len(encoded) > 2048:
            return
        observation, who = survey
        try:
            if (observation.channel is not self.channel or observation.index is not self.journal.state
                    or observation.network != self.room.network_generation or not self.room.connected(pk)
                    or self.room.links.get(pk) is not link or self.overview_voter(pk) != who
                    or self.journal.position() != observation.position):
                return
            _, value, _ = self.channel.open(who, store.decode(encoded), reply=stamp, purpose="overview-position")
            if (isinstance(value, dict) and type(value.get("epoch")) is int and value["epoch"] == self.state.epoch
                    and valid_position(value.get("position")) and value["position"] == observation.position):
                observation.observe(who, value["position"], link)
        except ERRORS:
            pass

    async def overlay_probe(self, pk, peer, link, cold):
        """Warm one first hop without granting a single vote.

        A higher position can start a separate certified log read. No reply
        counts towards a survey, a quorum barrier or a vote. A relay need not hold
        a seat. Address a real voter through that exact hop without hedging.
        """
        def valid():
            return (self.room.links.get(pk) is link and self.room.visible.get(pk) is peer
                    and self.room.connected(pk) and self.clean() and self.room.workspace.log is self.log)

        if not valid():
            return 1
        channel = self.channel
        who = next((v for v in self.state.voters if self.peer(v) == pk), None)
        target, route = pk, pk
        if not who:
            for voter in self.state.voters:
                target = self.peer(voter)
                route = self.room.replica_target(target) if target else None
                if isinstance(route, mesh.studio.Route) and self.room.studio.gateway(route) == pk:
                    who = voter
                    break
            else:
                return 2
        remote = self.room.links[target]
        index, generation = self.journal.state, self.room.network_generation
        start = time.monotonic()
        try:
            packet, nonce = channel.packet(who, "probe", {})
            async with asyncio.timeout(mesh_http.PROBE_DEADLINE):
                raw = await self.room.file_request(route, store.RPC, store.LIMIT, body=packet, control=mesh_http.WARM)
            if (channel is self.channel and valid() and self.peer(who) == target and who in self.state.voters
                    and self.room.links.get(target) is remote and self.room.replica_target(target) == route):
                reply = channel.open(who, raw, reply=nonce, purpose="probe")[1]
                self.record_read("warm", who, start, True)
                if self.room.network_generation == generation and self.journal.state is index:
                    self.probe_gap(who, reply)
                self.recovery.changed.set()
                if cold:
                    self.wake.set()
                return 2
        except ERRORS:
            pass
        if channel is self.channel:
            self.record_read("warm", who, start, False)
            if valid() and generation == self.room.network_generation and self.room.links.get(target) is remote:
                self.recovery.failed(who, start)
        return 5

    def record_read(self, phase, who, start, received):
        if self.channel and (card := self.log.active.get(who)):
            elapsed = time.monotonic() - start
            self.room.feed.timing.mark(phase, card["node"], stamp=time.time() - elapsed, age=elapsed,
                                       error=None if received else "unavailable")

    async def call(self, who, purpose, value, timeout=5, *, traffic=None):
        channel, pk = self.channel, self.peer(who)
        if not pk or self.problem:
            return
        target = self.room.replica_target(pk)
        continuation = self.vote_continuation(pk, purpose, value) if purpose in ("accept", "commit") else None
        if not target and not continuation:
            return

        generation = self.room.network_generation
        pairing = self.room.links.get(pk)
        probe = (self.room.probe_plan(target) if purpose == "probe"
                 and traffic in (None, mesh_http.RECOVERY) and target else None)

        async def request(route, *, backup=False):
            packet, nonce = channel.packet(who, purpose, value)
            link, here, peer = self.room.links.get(pk), self.room.here, self.room.visible.get(pk)
            options = dict(continuation=continuation) if continuation and route == pk else {}
            if purpose in ("offer", "probe", "page", "prepare", "accept", "commit"):
                options["control"] = traffic or {"offer": mesh_http.SURVEY, "page": mesh_http.MAINTENANCE}.get(
                    purpose, mesh_http.INTERACTIVE)
                if probe:
                    options["probe"] = probe
                    if backup:
                        options["control"] = mesh_http.HEDGE
            elif purpose == "data-page" and self.room.overlay_read(pk):
                options["repair"] = True
            try:
                raw = await self.room.file_request(route, store.RPC, store.LIMIT, body=packet, **options)
            except HTTPException as exc:
                if exc.status_code in (401, 403):
                    self.vote_paths.pop(pk, None)
                raise
            if channel is self.channel and self.peer(who) == pk and self.room.workspace.log is self.log:
                result = channel.open(who, raw, reply=nonce, purpose=purpose)[1]
                if purpose in ("page", "data-page") and value.get("pageEncoding") == "zlib":
                    result = store.unpack_page(result)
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

        def current():
            return (self.channel is channel and self.peer(who) == pk and self.room.replica_target(pk) == target
                    and generation == self.room.network_generation and self.room.links.get(pk) is pairing
                    and not (probe and probe.responded))

        running = []
        try:
            async with asyncio.timeout(timeout):
                preferred, until = self.preferred_rpc.get(who, (None, 0))
                prefer_relay = (preferred and until > time.monotonic() and purpose not in ("offer", "probe")
                                and self.room.rpc_relay(pk) == preferred)
                direct = self.room.connected(pk)
                if purpose not in READS or not direct and not probe:
                    return await request(preferred if prefer_relay else target or pk)
                # A streaming overview may be healthy while a new connection
                # to that member stalls. Keep the passive subscription alive.
                primary = preferred if prefer_relay else target
                first = asyncio.create_task(request(primary))
                running.append(first)
                done, _ = await asyncio.wait(running, timeout=min(probe.delay if probe else .8, timeout / 3))
                if done and not isinstance(first.exception(), mesh.RpcInterrupted):
                    return first.result()
                if not current():
                    return await first
                if prefer_relay:
                    self.preferred_rpc.pop(who, None)
                    route = pk
                elif direct:
                    self.slow_rpc[pk] = time.monotonic() + 15
                    route = self.room.rpc_relay(pk)
                else:
                    route = None
                # Prefer a different verified route. Otherwise race a new
                # signed probe on an independent HTTP/2 connection. Never
                # hedge a write, a ballot or a refusal. One outer deadline.
                if route:
                    running.append(asyncio.create_task(request(route)))
                elif (probe and not done and await probe.wait_spare(first, min(.8, timeout / 4))
                      and current() and not first.done()):
                    running.append(asyncio.create_task(request(primary, backup=True)))
                else:
                    return await first
                for completed in asyncio.as_completed(running):
                    try:
                        result = await completed
                    except (mesh.RpcInterrupted, mesh_http.NoSpare):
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
                        rollout=events.rollout(self.channel.signer, self.consent, self.log.version,
                                               self.journal.state),
                        frontier=self.journal.events.frontier() if admitted and self.state.streams else {},
                        checkpoint=self.checkpoints.hint() if admitted and self.state.streams else None,
                        index=self.journal.events.digest() if admitted else None,
                        catalogFormat=2, pageEncoding="zlib", placement=self.placement.local() if admitted else None)
        require(self.ready() and self.state.authorized(who))
        if method == "page":
            compact = body.get("pageEncoding") == "zlib"
            result = self.journal.page(body["position"], batch_bytes=64 * 1024 if compact else None)
            if result["rows"] and body.get("prefix"):
                result["rows"][0] = self.checkpoints.reference(result["rows"][0], body["prefix"],
                                                               body.get("known"))
            return store.pack_page(result) if compact else result
        if method in ("prepare", "accept", "commit"):
            if method == "prepare":
                self.checkpoints.defer()
            elif body["position"] == self.journal.position():
                if method == "accept":
                    body = self.checkpoints.expand(body)
                else:
                    body = dict(body, decision=self.checkpoints.expand(body["decision"]))
            epoch = self.journal.state.epoch
            result = self.journal.receive(who, method, body)
            if self.journal.state.epoch != epoch:
                # A certificate changes membership. It is not a current
                # reply to a read from this host.
                self.recovery.notify()
            return result
        if method == "probe":
            require(self.me in self.state.voters and not self.journal.pending())
            return dict(position=self.journal.position(), epoch=self.state.epoch)
        require(self.clean())
        if method == "retirement-receipt":
            return await self.retirement_receipt(who, body)
        if method in ("data-page", "data-push"):
            require(self.state.streams)
            if method == "data-page":
                if isinstance(body, dict) and body.get("pageEncoding") == "zlib":
                    require(set(body) == {"frontier", "pageEncoding"})
                    return store.pack_page(dict(pages=self.journal.events.missing(body["frontier"])))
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
        return self.recovery.confirmed()

    @foreground
    async def barrier(self):
        """Fresh majority read. No reusable authorization on a cached route."""
        require(self.clean(), INVALID)
        channel, journal, before = self.channel, self.journal, self.journal.state
        started = time.monotonic()
        try:
            async with asyncio.timeout(3):
                try:
                    return await self._verify_majority()
                except Unavailable:
                    # A simultaneous pin can invalidate a perfectly healthy
                    # read. Only retry this read, once, within the original
                    # budget. Never carry votes over to a different position.
                    if self.channel is not channel or not self.clean() or self.room.paused:
                        raise
                    if journal.state is before and journal.accepted_at and journal.pending():
                        if self.vault.get("system", "pending")["value"]["kind"] != "pin":
                            raise
                        await journal.advanced.wait()
                    if (self.channel is not channel or not self.clean() or self.room.paused
                            or journal.state.slot != before.slot + 1 or journal.state.epoch != before.epoch
                            or journal.state.pinned is before.pinned):
                        raise
                    return await self._verify_majority()
        except TimeoutError:
            if self.channel is channel and self.journal is journal and journal.state is before:
                self.recovery.timeout(started)
            raise Unavailable(NO_QUORUM) from None

    async def _verify_majority(self, *, recovery=False):
        started = time.monotonic()
        channel = self.channel
        journal, state = self.journal, self.state
        position = journal.position()
        network = self.room.network_generation
        # The projected data view can differ from the underlying control
        # state whenever there are events awaiting a checkpoint.
        index = journal.state
        replies = {}
        waiting = set()

        async def verify(peer):
            pk = self.peer(peer)
            if recovery and (not pk or not self.room.replica_target(pk)):
                task = asyncio.current_task()
                waiting.add(task)
                try:
                    pk = await self.recovery.wait_for_voter(peer, channel, index, network)
                finally:
                    waiting.discard(task)
            if not pk:
                return
            link = self.room.links[pk]
            start = time.monotonic()
            options = {"traffic": mesh_http.RECOVERY} if recovery else {}
            res = await self.call(peer, "probe", {}, timeout=3, **options)
            match = (isinstance(res, dict) and valid_position(res.get("position"))
                     and res["position"] == position and type(res.get("epoch")) is int
                     and res["epoch"] == state.epoch)
            if (not match and channel is self.channel and network == self.room.network_generation
                    and self.journal.state is index and self.room.links.get(pk) is link):
                self.recovery.failed(peer, start)
            if recovery and self.channel is channel:
                self.record_read("recovery", peer, start, match)
                if (not match and network == self.room.network_generation and self.journal.state is index
                        and self.room.links.get(pk) is link):
                    self.probe_gap(peer, res)
            if match and self.room.links.get(pk) is link:
                replies[peer] = pk, link
                return peer

        voters = set(state.voters)
        verified = set() if self.journal.pending() else {self.me} & voters
        # Give direct voters priority when several paths share one gateway.
        # All tasks still start together and a missing sibling cannot block.
        def indirect(who):
            pk = self.peer(who)
            return not (pk and self.room.connected(pk))

        tasks = [asyncio.create_task(verify(k)) for k in sorted(voters - verified, key=indirect)]
        try:
            remaining = set(tasks)
            while remaining:
                done, remaining = await asyncio.wait(remaining, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if peer := task.result():
                        verified.add(peer)
                # An arriving voter may race a slow live sibling. Once all
                # real requests finish there is nothing left to race. Free
                # this round now so the next arrival gets a fresh probe.
                if majority(voters, verified) or remaining <= waiting:
                    break
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if (self.channel is not channel or self.room.paused or journal.position() != position
                or network != self.room.network_generation or not self.clean()
                or set(self.state.voters) != voters or self.state.epoch != state.epoch
                or not majority(voters, verified) or recovery and journal.pending()
                or any(self.peer(who) != pk or self.room.links.get(pk) is not link
                       or recovery and not self.room.replica_target(pk)
                       for who, (pk, link) in replies.items() if who in verified)):
            raise Unavailable(NO_QUORUM)
        self.recovery.confirm(started, verified)
        return self.state

    async def broadcast(self, message):
        if self.ready():
            peers = self.state.active(self.log) - {self.me}
            await asyncio.gather(*(self.call(k, "commit", message, timeout=2) for k in peers))

    @foreground
    async def checkpoint(self):
        """Capture only a finite prefix. New telemetry cannot starve an edit."""
        journal = self.journal
        frontier = journal.events.frontier()
        while journal is self.journal:
            batch = events.page(d for d in journal.events.sorted if d["seq"] <= frontier.get(d["by"], 0))
            if not batch:
                return
            pinned = journal.state.pinned
            try:
                await journal.propose(self.call, self.broadcast, "pin", dict(pages=batch))
            except Conflict:
                # Another writer can certify part of this finite prefix while
                # we wait. Recompute only the remaining events, never the edit.
                if journal.state.pinned is pinned or not any(
                        journal.state.pinned.get(d["by"], events.EMPTY)[0] >= d["seq"] for d in batch):
                    raise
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
        if kind in events.KINDS and self.state.streams:
            return await self.publish(kind, data, op)
        with self.checkpoints.busy():
            return await self._submit_control(kind, data, op=op)

    async def _submit_control(self, kind, data, *, op=None):
        journal = self.journal
        if kind == "council" and data.get("automatic") is False:
            additions = set(data["voters"]) - set(self.state.voters)
            require(not additions or additions == await self.qualified_voters(additions),
                    "新增投票成员尚未完成同步，请稍后重试")
        raw = data["recovery"] if kind == "migrate" and set(data) == {"recovery"} else data
        plans = raw.get("plans", [raw]) if kind == "migrate" else []
        archives = any(plan.get("archives") for plan in plans)
        recovery = any(self.state.banned & self.state.legacy_actors.get(p["physical"], set()) for p in plans)
        if not recovery and (archives or kind == "annotate" and data.get("source") in self.state.banned):
            voters = self.state.voters
            require(majority(voters, await self.qualified_voters(voters, feature="catalog")),
                    "暂时无法核对已移出主机留下的记录，请稍后重试")
        if self.state.streams:
            if (archives or recovery or kind in ("correct", "annotate", "revoke") or
                    kind == "organize" and data["body"]["action"] in ("empty", "purge", "trash")):
                await self.checkpoint()
        if recovery:
            voters = self.state.voters
            require(majority(voters, await self.qualified_voters(voters, feature="recovery")),
                    "暂时无法安全核对已移出主机的旧队列，请稍后重试")
            data = dict(recovery=raw)
        require(self.journal is journal, INVALID)
        # Returning an existing operation's outcome is not fresh evidence.
        # A new proposal may update the hint only using its actual voters.
        sent, generation = time.monotonic(), self.room.network_generation

        async def announce(message):
            if (self.journal is journal and generation == self.room.network_generation
                    and self.ready() and not self.room.paused):
                self.recovery.confirm(sent, {vote["voter"] for vote in message["decision"]["votes"]})
            await self.broadcast(message)

        try:
            result = await journal.propose(self.call, announce, kind, data, op=op)
        except Unavailable:
            if self.journal is journal and generation == self.room.network_generation:
                self.recovery.timeout(sent)
            raise
        require(self.journal is journal and self.ready(), INVALID)
        return result

    def council(self, excluded=None):
        return self.placement.initial(excluded)

    async def revoke(self, key):
        await self.submit("revoke", dict(target=key, voters=self.council(key)))

    @foreground
    async def retirement_receipt(self, who, request):
        """Prove this survivor can use the profiles and read the frozen plans."""
        target, voters = request["target"], request["voters"]
        channel = self.channel

        def verify():
            require(self.channel is channel and self.clean() and target != self.me
                    and self.state.authorized(who) and not self.tasks.corrupt
                    and not self.reprints.dispatching
                    and request == retirement(self.state, who, target, self.log.version, voters), RETIRE_CHECK)
            pk = self.peer(target)
            require(not pk or not self.room.connected(pk), "请先停用退役主机上的服务并等待断开")
            for key in self.state.devices:
                require(self.tasks.guards.get(key, {}).get("group") == self.log.group and
                        self.devices.profile(key), RETIRE_CHECK)

        verify()
        # Independently reopen the encrypted store and replay the journal.
        # Download availability or a catalogue row alone is not a copy.
        index = self.journal.events.digest()
        required = set(self.content.entries()) | {index}
        required.update(d["profile"] for d in self.state.devices.values())
        required.update(r["sha"] for p in self.state.plans.values() for i in p["items"]
                        for r in [i["file"], *i["attachments"]])
        await self.content.verify_recovery()
        verify()
        require(required <= (self.content.audit or {}).get("restored", set())
                and not self.catalog.gaps.keys() - self.content.checked, RETIRE_CHECK)
        return sm.signed(channel.signer, RETIRE, dict(request=sm.digest(request), at=int(time.time())))

    @foreground
    async def retire(self, data):
        """Separate, opt-in operation for hardware still under the owner's control."""
        require(self.clean() and set(data) == {"node", "group", "version", "fingerprint", "epoch",
                                               "custody", "stopped", "keepDeviceCodes"}
                and all(data[k] is True for k in ("custody", "stopped", "keepDeviceCodes"))
                and data["group"] == self.log.group and data["version"] == self.log.version, INVALID)
        target = next((k for k, v in self.log.active.items() if v["node"] == data["node"]), None)
        require(target and target != self.me and sm.fingerprint(self.log.active[target]) == data["fingerprint"],
                INVALID)
        if target not in self.state.retirements:
            require(data["epoch"] == self.state.epoch, INVALID)
            pk = self.peer(target)
            require(not pk or not self.room.connected(pk), "请先停用退役主机上的服务并等待断开")
            await self.barrier()
            if self.state.streams:
                await self.checkpoint()
            survivors = self.state.active(self.log) - {target}
            qualified = await self.qualified_voters(survivors, feature="retire")
            voters = self.placement.withdrawal(target, qualified)
            require(majority(self.state.voters, qualified) and majority(voters, qualified), NO_QUORUM)
            request = retirement(self.state, self.me, target, data["version"], voters)
            peers = sorted(qualified)
            domains = self.placement.domains(qualified, time.monotonic())
            preferred = min(2, len(set(domains.values())))

            async def collect(k):
                try:
                    if k == self.me:
                        receipt = await self.retirement_receipt(self.me, request)
                    else:
                        receipt = await self.call(k, "retirement-receipt", request, timeout=180)
                    require(receipt and receipt["request"] == sm.digest(request))
                    sm.verify(k, RETIRE, receipt)
                    return k, receipt
                except ERRORS:
                    return None

            receipts = {}
            tasks = [asyncio.create_task(collect(k)) for k in peers]
            try:
                for future in asyncio.as_completed(tasks):
                    if reply := await future:
                        receipts[reply[0]] = reply[1]
                    if len(receipts) >= 2 and len({domains[k] for k in receipts}) >= preferred:
                        break
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            payload = dict(target=target, voters=voters, custody=True, receipts=receipts)
            require(self.clean() and self.log.version == data["version"], INVALID)
            verify_retirement(self.state, dict(data=payload, by=self.me, membership=self.log.version,
                                               at=int(time.time())))
            await self.submit("retire", payload)
        # A lost reply or interrupted membership save must not repeat the
        # electorate transition or turn an unrelated removal into retirement.
        require(self.state.retirements.get(target) == data["version"] and target in self.state.banned, INVALID)
        return self.room.workspace.change(dict(action="remove", **{
            k: data[k] for k in ("node", "group", "version", "fingerprint")}))

    async def catch_up(self, who, target, *, background=False):
        channel, journal = self.channel, self.journal
        rounds = 0
        while journal is self.journal and target[0] > journal.state.slot:
            if channel is not self.channel or self.room.paused or (background and rounds >= 4):
                break
            position = journal.position()
            request = dict(position=position)
            overlay = self.room.overlay_read(self.peer(who))
            requested = None
            if overlay and self.ready() and self.state.streams:
                requested = self.checkpoints.preview()
                request.update(prefix=requested[2], known=self.checkpoints.known(requested[0]),
                               pageEncoding="zlib")
            rounds += 1
            start = time.monotonic()
            result = await self.call(who, "page", request,
                                     timeout=mesh_http.PAGE_DEADLINE if background and overlay else 12)
            if overlay and self.channel is channel:
                self.record_read("log", who, start, result is not None)
            if (not isinstance(result, dict) or not isinstance(result.get("rows"), list)
                    or not result["rows"] or not valid_position(result.get("position"))
                    or journal is not self.journal or channel is not self.channel or self.room.paused):
                break
            if journal.position() != position:
                continue
            for decision in result["rows"]:
                journal.learn(self.checkpoints.expand(decision, requested=requested))
                requested = None
                if self.journal is not journal:
                    return
            target = result["position"]
            await asyncio.sleep(0)

    def probe_gap(self, who, reply):
        if (isinstance(reply, dict) and valid_position(reply.get("position"))
                and reply["position"][0] > self.journal.state.slot and self.room.overlay_read(self.peer(who))):
            self.start_log_repair(self.channel, [(who, reply["position"])])

    def start_log_repair(self, channel, ahead):
        # One authenticated higher position justifies a read, never a vote.
        # Give it a head start while a slower sibling is still being surveyed.
        pending = self.running.get("LogRepair")
        if channel is not self.channel or self.room.paused or not self.clean():
            return
        if not pending or pending.done():
            self.log_sources = {}
            self.running["LogRepair"] = asyncio.create_task(self.service_tick(
                "LogRepair", channel, self.repair_log, channel, self.log_sources))
        self.log_sources.update(ahead)

    async def repair_log(self, channel, sources):
        """Try each reported source once, including late replies to a slow survey."""
        tried = set()
        while untried := [key for key in sources if key not in tried]:
            if channel is not self.channel or self.room.paused or not self.clean():
                return
            who = max(untried, key=lambda key: sources[key][0])
            tried.add(who)
            before = self.journal.position()
            with contextlib.suppress(*sm.INVALID):
                await self.catch_up(who, sources[who], background=True)
            if self.channel is not channel:
                return
            if self.journal.position() != before:
                self.recovery.notify()
                return

    def check_offer(self, who, result):
        require(isinstance(result, dict) and check_consent(result["consent"], self.log) == who)
        consent, proof = result["consent"], result.get("supports")
        if proof is not None:
            events.check_capability(who, consent, proof)
        return consent, proof

    @foreground
    async def qualified_voters(self, members, *, feature=None):
        """Probe only candidates. Neither cached evidence nor this check grants a vote."""
        if not self.clean() or feature not in (None, "catalog", *events.PROTOCOLS):
            return set()
        channel, journal = self.channel, self.journal
        position, digest = journal.position(), journal.events.digest()
        candidates = set(members) & self.state.active(self.log)

        async def qualified(who):
            if who == self.me:
                return who
            result = await self.call(who, "offer", self.consent, timeout=3, traffic=mesh_http.INTERACTIVE)
            if self.channel is not channel:
                return
            try:
                consent, proof = self.check_offer(who, result)
                require(consent == self.state.joined[who] and valid_position(result.get("position"))
                        and position == result["position"])
                if feature in ("catalog", "recovery"):
                    # The authenticated v1 reply already carried this field.
                    require(type(result.get("catalogFormat")) is int and result["catalogFormat"] == 2)
                if self.state.streams:
                    require(proof)
                if feature != "catalog":
                    require(proof and result.get("index") == digest)
                required = self.state.required_protocols
                if feature not in (None, "catalog"):
                    required.add(feature)
                if required:
                    events.check_rollout(who, consent, result.get("rollout"), self.log.version,
                                         index=journal.state, features=required)
                return who
            except sm.INVALID:
                return

        checked = await asyncio.gather(*(qualified(k) for k in candidates))
        if (self.channel is not channel or not self.clean()
                or journal.position() != position or journal.events.digest() != digest):
            return set()
        return {k for k in checked if k}

    async def enable_streams(self, sponsor, offers, fresh):
        """Prefer the original certificate, including for mixed compatible builds."""
        state = self.state
        active = state.active(self.log)
        if (state.streams or len(state.voters) < min(len(active), 3) or self.journal.pending()
                or not majority(state.voters, fresh & self.placement.aligned)):
            return
        if active <= self.capabilities.keys():
            # An original sponsor may itself still wait for a non-participating
            # workspace member. Keep the original wire format in that case.
            if sponsor not in offers and active != set(self.log.active):
                sponsor = next((k for k in state.joined if k in offers and k in active), None)
            if sponsor == self.me:
                await self.submit("streams", {k: self.capabilities[k] for k in active})
            return
        # Only a current voter at this exact position can sponsor a partial
        # rollout. An older sponsor may continue ordinary housekeeping.
        support = {k: p for k, p in offers.items() if k in state.voters and k in self.placement.aligned
                   and p["epoch"] == state.epoch and p["position"] == self.journal.position()}
        if (majority(state.voters, support)
                and next(k for k in state.joined if k in support) == self.me):
            await self.submit("streams", {"rolling": support})

    async def sync(self, *, background=False):
        if self.problem or not self.channel or self.room.paused:
            return
        channel = self.channel
        surveys, frontiers, indexes, hints = {}, {}, {}, {}
        compressed = set()
        observation = Survey(self)
        fresh = {self.me}
        rollout = {}

        async def hello(who):
            start = time.monotonic()
            pk = self.peer(who)
            link = self.room.links.get(pk)
            overlay = self.room.overlay_read(pk)
            # Only scheduled surveys may wait for other members sharing the
            # same first hop. Ballots and explicit barriers have their own bounds.
            result = await self.call(who, "offer", self.consent, timeout=8 if overlay else 3)
            if overlay and self.channel is channel:
                self.record_read("survey", who, start, result is not None)
            if (result is None and self.channel is channel and self.room.network_generation == observation.network
                    and self.journal.state is observation.index and self.room.links.get(pk) is link):
                self.recovery.failed(who, start)
            if (result is None or self.channel is not channel or self.peer(who) != pk
                    or self.room.links.get(pk) is not link):
                return
            # A downgrade or malformed reply invalidates prior observations.
            # Never read a rolling activation proof from an earlier survey.
            self.capabilities.pop(who, None)
            self.catalog_formats.pop(who, None)
            try:
                consent, proof = self.check_offer(who, result)
                if proof is not None:
                    self.capabilities[who] = proof
                    fresh.add(who)
                    if result.get("rollout") is not None:
                        # Another membership revision may still serve a valid
                        # control prefix. Negotiate again after it catches up.
                        with contextlib.suppress(*sm.INVALID):
                            events.check_rollout(who, consent, result["rollout"], self.log.version)
                            rollout[who] = result["rollout"]
                self.offers[who] = consent
                fmt = result.get("catalogFormat")
                self.catalog_formats[who] = 2 if type(fmt) is int and fmt == 2 else 1
                frontiers[who] = result.get("frontier", {})
                if result.get("pageEncoding") == "zlib":
                    compressed.add(who)
                indexes[who] = result.get("index")
                position = result.get("position")
                if not valid_position(position):
                    return
                if (background and overlay and self.journal.state is observation.index
                        and observation.network == self.room.network_generation and position[0] > self.state.slot):
                    self.start_log_repair(channel, [(who, position)])
                # Observe the first matching quorum while slow peers, repairs
                # and placement checks continue. No early promotion or write.
                if (position[0] > observation.position[0] or result.get("rollout") is None or who in rollout
                        and rollout[who]["position"] == position
                        and rollout[who]["epoch"] == observation.index.epoch):
                    observation.observe(who, position, link)
                surveys[who] = result.get("placement"), time.monotonic() - start
                if isinstance(result.get("checkpoint"), dict):
                    hints[who] = result["checkpoint"]
                # Repair a lost final broadcast even if the peer hasn't
                # started its own pull yet. Large gaps use normal paged pulls.
                async def repair(peer, method, message, timeout):
                    digest = hints.get(peer, {}).get("prefix")
                    decision = self.checkpoints.reference(message["decision"], digest)
                    return await self.call(peer, method, dict(message, decision=decision),
                                           timeout=timeout, traffic=mesh_http.MAINTENANCE)

                if (self.clean() and await self.journal.repair_next(repair, who, position)
                        and self.channel is channel):
                    position = self.journal.position()
                    observation.observe(who, position, link)
                return who, position
            except sm.INVALID:
                return

        # A non-voting gateway and several voters may share two survey slots.
        peers = sorted((w for w in self.log.active if self.peer(w)), key=lambda w: w not in observation.voters)
        replies = await asyncio.gather(*(hello(w) for w in peers))
        if self.channel is not channel:
            return
        if background and self.journal.state is not observation.index:
            # A completed repair woke the next survey. Discard decisions based
            # on the old position, including placement and checkpoint hints.
            return
        heads = {k: p for response in replies if response for k, p in [response] if p}
        ahead = sorted(((k, p) for k, p in heads.items() if p[0] > self.state.slot), key=lambda t: -t[1][0])
        if background and self.clean() and any(self.room.overlay_read(self.peer(k)) for k, _ in ahead):
            self.start_log_repair(channel, ahead)
            # Do not sponsor a change or infer a majority from these stale heads.
            return
        for who, position in ahead:
            if self.channel is not channel:
                return
            if self.state.slot < position[0]:
                with contextlib.suppress(*sm.INVALID):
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
        rollout[self.me] = events.rollout(channel.signer, self.consent, self.log.version, self.journal.state)
        self.placement.observe(surveys, heads, time.monotonic(), indexes)
        # Never promote a paused/downgraded replica on the strength of an
        # old data digest. Existing seats still count until joint consensus.
        required = self.state.required_protocols
        rollout = {k: p for k, p in rollout.items() if events.supports(p, required)}
        compatible = fresh if not required else {
            k for k, p in rollout.items() if p["position"] == self.journal.position()
            and p["epoch"] == self.state.epoch}
        self.placement.current.intersection_update(compatible)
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
                    supports = rollout if required else self.capabilities
                    if (self.state.streams or required) and (who not in fresh or who not in supports):
                        continue
                    data = (dict(consent=consent, supports=supports[who])
                            if self.state.streams or required else consent)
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
            additions = set(target) - set(self.state.voters)
            if (target != self.state.voters and (not self.state.streams or additions <= self.placement.current)
                    and all(k == self.me or heads.get(k) == self.journal.position() for k in additions)):
                await self.submit("council", dict(voters=target))
                self.placement.choice = None
        if self.channel is not channel or not self.clean():
            return
        await self.enable_streams(sponsor, rollout, fresh)
        if self.channel is not channel or not self.clean():
            return
        self.progress = {k: p[0] for k, p in heads.items() if k in self.state.active(self.log)}
        matched = {k for k, p in heads.items() if p == self.journal.position()}
        if self.state.streams:
            if background and not self.room.paused:
                self.checkpoints.schedule(matched, surveys, hints)
            # A slow page must not hold the membership loop or a voting socket.
            # Drain one batch at a time. A later survey sees any remaining gap.
            pending = self.running.get("DataRepair")
            if pending and not pending.done():
                return
            if background and any(self.room.overlay_read(self.peer(w)) for w in frontiers):
                self.running["DataRepair"] = asyncio.create_task(self.service_tick(
                    "DataRepair", channel, self.repair_data, channel, frontiers, compressed))
            else:
                await self.repair_data(channel, frontiers, compressed)

    async def repair_data(self, channel, frontiers, compressed=()):
        """Ask any authorized replica, not only the producer, for missing data."""
        for who, frontier in frontiers.items():
            if self.channel is not channel or self.room.paused or not self.clean():
                return
            if not isinstance(frontier, dict) or not self.state.authorized(who):
                continue
            for _ in range(4):
                local = self.journal.events.frontier()
                if not any(type(n) is int and n > local.get(k, 0) for k, n in frontier.items()):
                    break
                overlay = self.room.overlay_read(self.peer(who))
                start = time.monotonic()
                # An old peer interprets the entire request as its frontier.
                # Only use the envelope after a verified offer in this round.
                request = dict(frontier=local, pageEncoding="zlib") if overlay and who in compressed else local
                answer = await self.call(who, "data-page", request, timeout=mesh_http.PAGE_DEADLINE if overlay else 3)
                if overlay and self.channel is channel:
                    self.record_read("catchup", who, start, answer is not None)
                if (not isinstance(answer, dict) or not answer.get("pages")
                        or self.channel is not channel or self.room.paused or not self.clean()
                        or not self.state.authorized(who)):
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
        self.recovery.notify()
        self.wake.set()

    async def service_tick(self, name, channel, tick, *args):
        if channel is not self.channel or not self.clean():
            return
        try:
            await tick(*args)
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
                await self.sync(background=background)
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
                job = self.service_tick(type(service).__name__, channel, service.tick)
                if background:
                    self.running[service] = asyncio.create_task(job)
                else:
                    await job

    async def run(self):
        recovery = asyncio.create_task(self.recovery.run())
        try:
            while True:
                self.wake.clear()
                await self.tick(background=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), 5 if self.channel else 60)
                await asyncio.sleep(0.15)
        finally:
            recovery.cancel()
            for worker in self.running.values():
                worker.cancel()
            await asyncio.gather(recovery, *self.running.values(), return_exceptions=True)
            self.running.clear()
            self.disconnect()

    def readiness_key(self):
        """Tab continuity only. A changed enrollment must discard open edits."""
        return sm.digest(["readiness", self.state.group, self.me, self.log.version, self.state.epoch, self.consent])

    def readiness(self):
        if not self.ready():
            return dict(ready=False)
        return dict(ready=True, readinessKey=self.readiness_key(), revision=self.state.slot,
                    quorumObserved=self.can_edit(), localWrites=bool(self.state.streams and self.clean()))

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
        out.update(self.readiness(), epoch=state.epoch, majority=len(voters)//2+1,
                   placement=self.placement.status(),
                   version=self.log.version, domainRevision=state.domain_revision,
                   local=self.log.active[self.me]["node"],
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
        if (request.client is None or mesh.TUNNEL in request.scope or request.scope.get("labtender.mcp")
                or (request.client.host != "127.0.0.1" and not request.scope.get("labtender.remote"))):
            raise HTTPException(403)

    def install(self, admin):
        @admin.post(store.RPC)
        async def exchange(request: Request):
            return await self.exchange(request)

        @admin.get("/manage/studio/readiness")
        async def readiness(request: Request):
            self.local(request)
            # No member survey, replica scan, or write authorization.
            return self.readiness()

        @admin.get("/manage/studio/health")
        async def health(request: Request):
            self.local(request)
            result = self.diagnostics()
            if (request.query_params.get("timing") == "1" and request.client.host == "127.0.0.1"
                    and not request.scope.get("labtender.remote") and self.ready() and not self.room.paused):
                nodes = {self.log.active[who]["node"] for who in self.state.active(self.log)}
                result["timing"] = self.room.feed.timing.report(nodes)
                result["journalOpen"] = self.journal.replay
                result["checkpoint"] = self.checkpoints.diagnostics()
                result["controlPools"] = {
                    self.log.active[who]["node"]: entry[3].report() for who in self.state.active(self.log)
                    if (pk := self.peer(who)) and (entry := self.room.background.get(pk))
                    and entry[0] is self.room.visible.get(pk) and entry[1] is self.room.links.get(pk)}
            return result

        @admin.post("/manage/studio/retire")
        async def retire(request: Request):
            self.local(request)
            if (not request.client or request.client.host != "127.0.0.1" or request.scope.get("labtender.remote")
                    or request.scope.get("labtender.shortcut")):
                raise HTTPException(403)
            try:
                return await self.retire(await mesh.settings_body(request))
            except Conflict as exc:
                raise HTTPException(409, str(exc)) from None
            except HTTPException:
                raise
            except ERRORS:
                raise HTTPException(409, INVALID) from None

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
