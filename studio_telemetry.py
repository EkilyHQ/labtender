"""Display-only readings for authorized studios.

Core NATS and the single-hop fallback use the same recipient-bound frames.
Nothing learned here is a Mesh route, receipt, lease or RPC.
"""
import asyncio
import contextlib
import json
import logging
import math
import re
import sqlite3
import time

from cryptography.exceptions import InvalidTag

import mesh_feed
from studio_mesh import DISPLAY_LEAD
import studio_members as sm
import studio_store

PURPOSE = "telemetry-v1"
PREFIX = "labtender.live.v1."
LIMIT = 128 * 1024
STATES = frozenset("ONLINE IDLE RUNNING PREPARE PAUSE SLICING STOPPED FINISH CANCELLED CANCELED FAILED".split())
INVALID = sm.INVALID + (InvalidTag, IndexError)
log = logging.getLogger("uvicorn.error")


def configured(room, home):
    path = home / "live-nats.json"
    try:
        if not path.exists():
            return None
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
            raise ValueError()
        obj = json.loads(path.read_bytes())
        sm.require(set(obj) == {"port", "token"} and type(obj["port"]) is int
                   and 1 <= obj["port"] <= 65535 and isinstance(obj["token"], str)
                   and 16 <= len(obj["token"]) <= 1024 and obj["token"].isprintable())
        return Live(room, obj["port"], obj["token"])
    except (OSError, *sm.INVALID):
        log.warning("Ignoring invalid local live-nats.json")
        return None


def number(v):
    return type(v) in (int, float) and math.isfinite(v)


def subject(group, member):
    return sm.digest([PURPOSE, group, member])


def valid(row, devices, now, *, historical=False):
    if not isinstance(row, dict) or set(row) != {"physical", "revision", "updated", "state", "progress"}:
        return False
    desc = devices.get(row["physical"]) if isinstance(row["physical"], str) else None
    progress = row["progress"]
    return (desc and not desc["rotate"] and type(row["revision"]) is int
            and desc["revision"] == row["revision"] and number(row["updated"])
            and 0 < row["updated"] <= now and (historical or now - row["updated"] < 45)
            and isinstance(row["state"], str) and row["state"] in STATES
            and (progress is None or number(progress) and 0 <= progress <= 100))


class Readings:
    mesh_only = True

    def __init__(self, room):
        self.room = room
        self.channel = None
        self.version = None
        self.frames = {}
        self.peers = {}
        self.pairings = {}
        self.last = {}
        self.checkpoint = {}

    def refresh(self, *, display=False):
        room = self.room
        c = room.center
        if not ((display or room.available) and not room.identity_mismatch
                and not room.paused and (self.mesh_only or not room.overlay_only) and c and c.ready()):
            self.channel = None
            self.frames.clear()
            self.peers.clear()
            self.pairings.clear()
            self.last.clear()
            self.checkpoint.clear()
            return False
        if (not self.channel or self.channel.log is not c.log or self.channel.key is not room.key
                or self.version != c.log.version):
            # Keep the envelope replay cache separate from control traffic.
            self.channel = studio_store.Channel(room.key, c.log)
            self.version = c.log.version
            self.frames.clear()
            self.last.clear()
            self.checkpoint.clear()
        peers, pairings = {}, {}
        for who in c.state.active(c.log) - {c.me}:
            card = c.log.active[who]
            pk = room.compute_member(card["node"])
            if pk and room.links[pk]["key"] == card["key"] and not room.links[pk].get("snapshotDenied"):
                peers[subject(c.log.group, who)] = who
                pairings[pk] = who
        self.peers = peers
        self.pairings = pairings
        for who in self.frames.keys() - set(peers.values()):
            del self.frames[who]
        return True

    def local(self, sample):
        """Only local monitored profiles. Never send filenames, tasks or configuration."""
        c = self.room.center
        now = time.time()
        if not sample or not 0 <= now - sample["timestamp"] < mesh_feed.FRESH or sample.age() >= mesh_feed.FRESH:
            return
        identities = self.room.shared.identities()
        readings = {}
        for dev in c.devices.observations(sample["devices"]):
            key = identities.get(dev["id"])
            row = dict(physical=key, revision=dev.get("studioRevision"), updated=dev.get("updated"),
                       state=dev.get("state"), progress=dev.get("progress"))
            if dev.get("online") is True and valid(row, c.state.devices, now):
                readings[key] = row
        return dict(session=sample.session, number=sample.number, stamp=sample["timestamp"],
                    age=sample.age(), rows=list(readings.values()))

    def receive(self, topic, raw, *, gateway=None):
        if len(raw) > LIMIT:
            return False
        try:
            if not self.refresh():
                return False
            who = self.peers.get(topic)
            if not who:
                return False
            _, frame, _ = self.channel.open(who, raw, purpose=PURPOSE)
            now, tick = time.time(), time.monotonic()
            sm.require(isinstance(frame, dict) and set(frame) == {"session", "number", "stamp", "age", "rows"}
                       and re.fullmatch("[0-9a-f]{16}", frame["session"])
                       and type(frame["number"]) is int and 0 < frame["number"] < 2**63
                       and number(frame["stamp"]) and number(frame["age"]) and frame["age"] >= 0
                       and frame["stamp"] <= now + DISPLAY_LEAD
                       and isinstance(frame["rows"], list) and len(frame["rows"]) <= 256)
            # Bound a leading host clock by the authenticated source sample.
            # Charge the skew against freshness and keep raw stamps for ordering.
            age = abs(now-frame["stamp"]) + frame["age"]
            sm.require(age < mesh_feed.FRESH)
            lead = max(0, frame["stamp"] - now)
            old = self.frames.get(who)
            if old:
                sm.require(frame["stamp"] > old["stamp"] and
                           (frame["session"] != old["session"] or frame["number"] > old["number"]))
            rows = {}
            for row in frame["rows"]:
                sm.require(valid(row, self.room.center.state.devices, frame["stamp"])
                           and row["physical"] not in rows)
                rows[row["physical"]] = dict(row, updated=row["updated"] - lead) if lead else row
            self.frames[who] = dict(stamp=frame["stamp"], session=frame["session"],
                                    number=frame["number"], rows=rows, received=now,
                                    expires=tick + mesh_feed.FRESH - age)
            if rows or old and old["rows"]:
                node = self.room.center.log.active[who]["node"]
                if gateway:
                    self.room.feed.timing.mark("passive", gateway, source=node, hops=2,
                                               stamp=frame["stamp"], clock=frame, age=age)
                else:
                    self.room.feed.timing.mark("nats", node, stamp=frame["stamp"], clock=frame, age=age)
                self.room.feed.notify(dashboard_only=True)
            return True
        except INVALID:
            return False

    def saved(self, key, now):
        c = self.room.center
        if key not in self.last:
            try:
                self.last[key] = c.vault.get("telemetry-last", key)
            except (OSError, sqlite3.Error, *INVALID):
                return
        old = self.last[key]
        if (isinstance(old, dict) and old.get("member") in self.peers.values()
                and old.get("membership") == c.log.version
                and valid(old.get("row"), c.state.devices, now, historical=True)
                and old["row"]["physical"] == key):
            return old["row"]

    def remember(self, key, member, row, tick, *, final=False):
        # Only checkpoint data actually shown in the absence of a live Mesh
        # observation. Never write to a printer, queue, event log or route.
        c = self.room.center
        self.last[key] = dict(row=row, member=member, membership=c.log.version)
        prior = self.checkpoint.get(key)
        if not prior or prior[0] != row["state"] or tick - prior[1] >= 15 or final and prior[2] != row:
            try:
                c.vault.put("telemetry-last", key, self.last[key])
                self.checkpoint[key] = row["state"], tick, row
            except (OSError, sqlite3.Error):
                pass

    def display(self, devices):
        # A damaged optional checkpoint must not take down the dashboard.
        with contextlib.suppress(OSError, sqlite3.Error, *INVALID):
            self._display(devices)

    def _display(self, devices):
        if not self.refresh(display=True):
            return
        now, tick = time.time(), time.monotonic()
        for d in devices:
            # Never turn a read channel into a connection or change queue bindings.
            if d.get("alternateOf") or d.get("online") or not d.get("studioPhysical"):
                continue
            key = d["studioPhysical"]
            current = self.saved(key, now)
            member = None
            for who, frame in self.frames.items():
                row = frame["rows"].get(key)
                if (row and self.room.available and tick < frame["expires"]
                        and frame["received"] <= now < frame["stamp"] + mesh_feed.FRESH
                        and valid(row, self.room.center.state.devices, now)
                        and (not current or row["updated"] >= current["updated"])):
                    member, current = who, row
            if current and current["updated"] >= (d.get("updated") or 0):
                if member:
                    self.remember(key, member, current, tick)
                    d["telemetryOnly"] = True
                elif key in self.checkpoint and self.checkpoint[key][2] != current:
                    self.remember(key, self.last[key]["member"], current, tick, final=True)
                d.update(state="OFFLINE", connection="stale", online=False, canReprint=False,
                         jobId=None, lastState=current["state"], updated=current["updated"],
                         progress=current["progress"], minutes=None)
                if d.get("printQueue"):
                    d["printQueue"] = dict(d["printQueue"], readOnly=True)


class Live(Readings):
    mesh_only = False

    def __init__(self, room, port, token):
        super().__init__(room)
        self.port, self.token = port, token

    async def session(self, client):
        channel = self.channel
        me = subject(channel.log.group, channel.me)
        prefix = PREFIX + me + "."

        async def receive(msg):
            if msg.subject.startswith(prefix):
                self.receive(msg.subject[len(prefix):], msg.data)

        await client.subscribe(prefix + "*", cb=receive, pending_msgs_limit=64,
                               pending_bytes_limit=2 * LIMIT)
        await client.flush(timeout=2)
        sent, had_rows = None, False
        while client.is_connected and self.refresh() and channel is self.channel:
            sample = self.room.feed.latest
            if sample and sample is not sent:
                sent = sample
                payload = self.local(sample)
                if payload and (payload["rows"] or had_rows):
                    had_rows = bool(payload["rows"])
                    for topic, who in list(self.peers.items()):
                        if not self.refresh() or channel is not self.channel or self.peers.get(topic) != who:
                            break
                        packet, _ = channel.packet(who, PURPOSE, payload)
                        if len(packet) <= LIMIT:
                            await client.publish(PREFIX + topic + "." + me, packet)
                    await client.flush(timeout=2)
            await mesh_feed.wait_for_change(self.room.feed.changed, timeout=1)

    async def run(self):
        # Never let broker availability hold up the local collector. Do not
        # buffer disconnected publishes or follow server discovery off loopback.
        from nats.aio.client import Client
        from nats.errors import Error

        async def ignored(_):
            pass

        failures = 0
        # The broker may start after this host. Also give a recently lost
        # connection the same fast recovery window as a Mesh peer.
        recent = time.monotonic()
        while True:
            client = None
            try:
                if not self.refresh():
                    await asyncio.sleep(1)
                    continue
                client = Client()
                async with asyncio.timeout(3):
                    await client.connect(servers=[f"nats://127.0.0.1:{self.port}"],
                                         token=self.token, name="Labtender", allow_reconnect=False,
                                         max_reconnect_attempts=1, reconnect_time_wait=.2,
                                         connect_timeout=1, error_cb=ignored, pending_size=0,
                                         ping_interval=2, max_outstanding_pings=2, no_echo=True)
                failures = 0
                try:
                    await self.session(client)
                finally:
                    recent = time.monotonic()
            except (OSError, Error, TimeoutError, sqlite3.Error, *INVALID) as exc:
                if failures == 0:
                    log.warning("Independent telemetry unavailable (%s)", type(exc).__name__)
                failures = min(5, failures + 1)
            finally:
                if client is not None:
                    with contextlib.suppress(Error, OSError, TimeoutError):
                        async with asyncio.timeout(2):
                            await client.close()
            await asyncio.sleep(mesh_feed.retry_delay(failures, recent))


# A stream can be healthy in just one direction. Keep the route directory
# strictly bidirectional. When D can poll B but B cannot poll D, B asks
# its direct monitors A for envelopes sealed to D. Only A can originate a
# reading. B may pass it on once, unchanged, to the intended subscriber.
MAX_TARGETS = 8
OPTIONAL_ERRORS = (OSError, sqlite3.Error, *INVALID)


class Relay:
    def __init__(self, room):
        self.room = room
        self.fallback = Readings(room)
        self.channel = None
        self.viewers = {}
        self.requests = {}
        self.mail = {}
        self.sample = None
        self.sealed = {}

    @property
    def view(self):
        return (self.room.live_readings if self.room.live_readings and not self.room.overlay_only
                else self.fallback)

    def reset(self):
        self.viewers.clear()
        self.requests.clear()
        self.mail.clear()
        self.sample = None
        self.sealed.clear()

    def partners(self):
        view = self.view
        ready = view.refresh()
        if not ready or self.channel is not view.channel:
            self.reset()
            self.channel = view.channel
        if not ready:
            return {}
        # A viewer need not be dialable by this host. Require its original
        # pairing, current key, active membership and snapshot permission.
        peers = view.pairings
        tick = time.monotonic()
        for cache in (self.viewers, self.requests, self.mail):
            for who, (until, _) in list(cache.items()):
                if until <= tick or who not in peers.values():
                    del cache[who]
        return peers

    def one_way(self, pk):
        return not self.room.connected(pk) or self.room.quality.get(pk, {}).get("interrupted", False)

    def local_packet(self, target):
        sample = self.room.feed.latest
        if not sample or sample.age() >= mesh_feed.FRESH:
            return
        key = sample.session, sample.number
        if key != self.sample:
            self.sample = key
            self.sealed.clear()
        frame = self.view.local(sample)
        if not frame or not frame["rows"]:
            return
        # A profile or monitor can be withdrawn within a collector period.
        # Revalidate it even when reusing the ciphertext on another link.
        prior = self.sealed.get(target)
        if not prior or prior[0] != frame["rows"]:
            raw, _ = self.channel.packet(target, PURPOSE, frame)
            if len(raw) > LIMIT:
                return
            self.sealed[target] = frame["rows"], raw.decode("utf-8")
        return self.sealed[target][1]

    def outgoing(self, pk, *, overlay=False):
        """Only called inside an authenticated, negotiated overview stream."""
        try:
            peers = self.partners()
            # The caller has already rechecked TUNNEL. A verified inbound
            # overlay may have no discoverable address in the reverse direction.
            if pk not in peers or not (self.room.trusted(pk) or overlay and pk not in self.room.visible):
                return
            who = peers[pk]
            self.viewers[who] = time.monotonic() + mesh_feed.FRESH, None
            result = {}
            if not self.one_way(pk) and self.room.snapshots.get(pk):
                want = [other for k, other in peers.items()
                        if k != pk and other in self.viewers and self.one_way(k)]
                if want:
                    result["want"] = sorted(want)[:MAX_TARGETS]
            # Only an active, direct peer can solicit sealed LOCAL data.
            # Never re-export a delivered or cached frame to another relay.
            if who in self.requests and not self.one_way(pk):
                for target in self.requests[who][1]:
                    if target != who and target in peers.values() and (packet := self.local_packet(target)):
                        result.setdefault("pass", {})[target] = packet
            if self.one_way(pk):
                for k, origin in peers.items():
                    if k != pk and origin in self.mail and not self.one_way(k):
                        if packet := self.mail[origin][1].get(who):
                            result.setdefault("read", {})[origin] = packet
                            if len(result["read"]) >= MAX_TARGETS:
                                break
            if result and len(sm.canonical(result)) <= LIMIT:
                return result
        except OPTIONAL_ERRORS:
            return

    def incoming(self, pk, data):
        """A hint cannot create a route, renew a host or authorize a write."""
        if data is None and not (self.requests or self.mail):
            return False
        try:
            peers = self.partners()
            if pk not in peers or self.one_way(pk):
                return False
            who = peers[pk]
            old = self.requests.pop(who, (0, []))[1], self.mail.pop(who, (0, {}))[1]
            if not isinstance(data, dict) or not data or len(sm.canonical(data)) > LIMIT:
                return old != ([], {})
            want, packets, reads = (data.get("want", []), data.get("pass", {}), data.get("read", {}))
            sm.require(isinstance(want, list) and isinstance(packets, dict) and isinstance(reads, dict)
                       and max(len(want), len(packets), len(reads)) <= MAX_TARGETS)
            allowed = set(peers.values()) - {who}
            want = sorted({target for target in want if isinstance(target, str) and target in allowed})
            mail = {}
            for target, raw in packets.items():
                if target not in allowed or target not in self.viewers or not isinstance(raw, str):
                    continue
                # Authenticate before transit. The destination independently
                # opens the sealed reading and checks the original sample time.
                with contextlib.suppress(*INVALID):
                    packet = self.channel.verified_envelope(who, target, raw, purpose=PURPOSE)
                    if isinstance(packet["box"], str) and sm.canonical(packet) == raw.encode("utf-8"):
                        mail[target] = raw
            until = time.monotonic() + mesh_feed.FRESH
            if want:
                self.requests[who] = until, want
            if mail:
                self.mail[who] = until, mail
            for origin, raw in reads.items():
                if origin in allowed and isinstance(raw, str):
                    topic = subject(self.channel.log.group, origin)
                    self.view.receive(topic, raw.encode("utf-8"), gateway=self.room.links[pk]["node"])
            return old != (want, mail)
        except OPTIONAL_ERRORS:
            return False
