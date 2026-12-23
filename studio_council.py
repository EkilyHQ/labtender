"""Failure-domain placement for the studio electorate. Hints are never votes.

Only the journal installs a slate. Its joint-majority certificate is also the
source of the service roster. A peer does not get a bot grant by voting.
"""
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
import os
import shutil
import time

import studio_members as sm
from studio_plans import majority

# A survey is passive. A disconnected replica can neither shorten these
# windows nor compute a smaller electorate to make itself writable.
QUALIFY = 60
MISSING = 180
SETTLE = 45
COOLDOWN = 600
HINT_LIFE = 600
SIZE = 3


def gateway_tag(group):
    """Group-scoped equality hint, never a subnet, SSID, MAC or routable IP.

    Only use an already resolved link-layer neighbour for a default route.
    There is no packet, DNS lookup or route change, including on a VPN.
    """
    if not os.path.exists("/proc/net/route"):
        return None
    try:
        routes = Path("/proc/net/route").read_text().splitlines()[1:]
        arp = Path("/proc/net/arp").read_text().splitlines()[1:]
        names = {}
        for line in routes:
            iface, dst, hop, flags, *_ = line.split()
            if dst == "00000000" and hop != "00000000" and int(flags, 16) & 3 == 3:
                ip = ".".join(map(str, bytes.fromhex(hop)[::-1]))
                names[iface, ip] = True
        for line in arp:
            ip, _, flags, addr, _, iface = line.split()
            if ((iface, ip) in names and int(flags, 16) & 2 and
                    len(bytes.fromhex(addr.replace(":", ""))) == 6 and addr != "00:00:00:00:00:00"):
                return sm.digest(["studio-local-link", group, addr.lower()])
    except (ValueError, OSError, UnicodeError):
        pass
    return None


def groups(keys, labels, edges):
    """Connected components of confirmed labels and correlated path hints.

    An unknown singleton is a possible alternative, never a verified domain
    for replica safety. Disjoint explicit assignments override a weak hint.
    """
    keys = set(keys)
    colors = {k: labels.get(k, "").casefold() for k in keys}
    roots = {k: k for k in keys}
    def merge(a, b):
        a, b = sorted((roots[a], roots[b]))
        if a == b or (colors[a] and colors[b] and colors[a] != colors[b]):
            return
        colors[a] = colors[a] or colors[b]
        for k, root in roots.items():
            if root == b:
                roots[k] = a
    by_label = {}
    for k in sorted(keys):
        if colors[k]:
            merge(k, by_label.setdefault(colors[k], k))
    for a, b in sorted(edges):
        if a in keys and b in keys:
            merge(a, b)
    return roots


def choose(keys, voters, domains, scores, unavailable=()):
    """Choose a complete target. Keep the existing set for equivalent slates."""
    keys, old = sorted(set(keys)), set(voters)
    seats = max(len(old), min(SIZE, len(keys)))
    if len(keys) < seats:
        return sorted(old)
    lost = set(unavailable)
    def rank(slate):
        return (sum(k not in lost for k in slate),
                len({domains.get(k, k) for k in slate}),
                sum(bool(scores.get(k, 0)) for k in slate),
                sum(scores.get(k, 0) + (12 if k in old else 0) for k in slate),
                len(old.intersection(slate)))
    return list(max(combinations(keys, seats), key=rank))


@dataclass
class Observation:
    first: float
    last: float
    replies: int = 0
    health: float = 1.
    latency: float = 0.
    capacity: int = 0
    storage: bool = True


class Council:
    def __init__(self, center):
        self.c = center
        self.reset()

    def reset(self):
        self.born = time.monotonic()
        self.samples = {}
        self.aligned = set()
        self.current = set()
        self.edges = {}
        self.paths = {}
        self.choice = None
        self.hint = None
        self.expiry = 0
        self.identity = None
        self.formats = {}

    def local(self):
        c = self.c
        now = time.monotonic()
        if not self.hint or self.expiry <= now:
            fingerprint = gateway_tag(c.log.group) if c.room.lan_enabled else None
            storage = False
            try:
                storage = shutil.disk_usage(c.root).free >= 128 * 1024 * 1024
            except OSError:
                pass
            self.hint = dict(link=fingerprint, storage=storage, capacity=min(16, os.cpu_count() or 1))
            self.expiry = now + 60
        near = []
        if c.room.lan_enabled:
            for key in c.state.active(c.log) - {c.me}:
                pk = c.peer(key)
                route = getattr(c.room.visible.get(pk), "direct", None)
                if pk and route and route.source and c.room.connected(pk):
                    near.append(key)
        return dict(self.hint, near=sorted(near), version=1)

    def record(self, who, hint, latency, now):
        if not (isinstance(hint, dict) and hint.get("version") == 1
                and isinstance(hint.get("near"), list) and len(hint["near"]) <= 128
                and all(isinstance(k, str) and sm.studio.SEAL.fullmatch(k) for k in hint["near"])
                and type(hint.get("capacity")) is int and 0 < hint["capacity"] <= 16
                and type(hint.get("storage")) is bool
                and (hint.get("link") is None or isinstance(hint["link"], str)
                     and sm.studio.SEAL.fullmatch(hint["link"]))):
            return
        self.formats[who] = 1
        obs = self.samples.get(who)
        if not obs or now - obs.last > QUALIFY:
            obs = self.samples[who] = Observation(now, now)
        obs.replies += 1
        obs.last = now
        obs.health = .85 * obs.health + .15
        obs.capacity, obs.storage = hint["capacity"], hint["storage"]
        obs.latency = .85 * obs.latency + .15 * min(4, latency)
        if tag := hint["link"]:
            self.paths[who] = (tag, now)
        if self.c.channel:
            for peer in hint["near"]:
                if peer in self.c.log.active and peer != who:
                    self.edges[tuple(sorted((who, peer)))] = now

    def domains(self, active, now):
        links = {e for e, seen in self.edges.items() if now - seen < HINT_LIFE}
        tags = {}
        for k, (tag, seen) in self.paths.items():
            if now - seen < HINT_LIFE:
                links.add(tuple(sorted((k, tags.setdefault(tag, k)))))
        return groups(active, self.c.state.domains, links)

    def observe(self, replies, heads, now, indexes=None):
        c = self.c
        self.record(c.me, self.local(), 0, now)
        for who, obs in self.samples.items():
            if who != c.me and who not in replies:
                obs.health *= .85
        for who, (hint, latency) in replies.items():
            self.record(who, hint, latency, now)
        self.aligned = {c.me} | {k for k, h in heads.items() if h == c.journal.position()}
        digest = c.journal.events.digest()
        self.current = {k for k in self.aligned if k == c.me or indexes is None or indexes.get(k) == digest}

    def settled(self):
        # Avoid replacing a healthy service roster twice during an upgrade.
        # Only the initial automatic roster needs the observation window.
        state = self.c.state
        return (not state.automatic or bool(state.placed_at) or len(state.active(self.c.log)) <= SIZE
                or (self.choice is None and time.monotonic() - self.born >= QUALIFY + SETTLE))

    def initial(self, excluded=None):
        c = self.c
        keys = c.state.active(c.log) - {excluded}
        old = set(c.state.voters) & keys
        if len(old) >= min(len(keys), SIZE):
            return sorted(old)
        domains = self.domains(keys, time.monotonic())
        # Preserve every existing voter while expanding from one or two.
        order = list(old)
        for k in sorted(keys - old, key=lambda k: list(c.state.joined).index(k)):
            if len(order) >= SIZE:
                break
            possible = [p for p in c.state.joined if p in keys and p not in order]
            occupied = {domains[p] for p in order}
            order.append(max(possible, key=lambda p: (domains[p] not in occupied, p in self.samples)))
        return sorted(order)

    def replacement(self, now):
        c = self.c
        state, active = c.state, c.state.active(c.log)
        old = set(state.voters)
        if (not state.automatic or len(old) != SIZE or len(active) <= SIZE
                or not old <= active or not majority(old, self.aligned)
                or now - self.born < QUALIFY or c.journal.pending()):
            self.choice = None
            return
        candidates, scores, lost = set(old), {}, set()
        for k in active:
            obs = self.samples.get(k)
            if not obs or now - obs.last >= MISSING:
                if now - self.born >= MISSING:
                    lost.add(k)
                continue
            if not obs.storage:
                if now - obs.first >= QUALIFY:
                    lost.add(k)
                continue
            # Low-resolution scores avoid churn on small latency changes.
            scores[k] = 1 + min(obs.capacity, 8) + int(obs.health*5)*4 - int(obs.latency/1.5)
            if (k in self.current and now - obs.first >= QUALIFY and obs.replies >= 4
                    and obs.health >= .7 and now - obs.last < 12):
                candidates.add(k)
        if len(candidates) <= SIZE:
            self.choice = None
            return
        for k in old - lost:
            if k not in self.samples or now - self.samples[k].last > 15:
                self.choice = None
                return
        proposed = choose(candidates, old, self.domains(active, now), scores, lost)
        if (proposed == sorted(old) or not majority(proposed, self.aligned)
                or not set(proposed).difference(old) <= self.current
                or (not old.intersection(lost) and time.time() - state.placed_at < COOLDOWN)):
            self.choice = None
            return
        if not self.choice or self.choice[0] != proposed:
            self.choice = proposed, now
        elif now - self.choice[1] >= SETTLE:
            return proposed

    def status(self):
        c = self.c
        active = c.state.active(c.log)
        roots = self.domains(active, time.monotonic())
        return dict(automatic=c.state.automatic,
                    distinct=len({roots[k] for k in c.state.voters if k in active}),
                    correlated=[c.log.active[k]["node"] for k in sorted(active)
                                if any(k != peer and roots[k] == roots[peer] for peer in active)],
                    pending=bool(self.choice))
