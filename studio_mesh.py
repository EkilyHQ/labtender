"""Device-only paths learned from mutually authenticated Labtender neighbours.

A path is a sequence of installation IDs, never an address or a URL. Keep
these short-lived advertisements separate from pairings, keys and backups.
"""

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass

import device_support
import peer_details

QUERY = "studio=1"
MAX_HOPS = 8
MAX_HOSTS = 64
MAX_BYTES = 1024 * 1024
NODE = re.compile(r"[a-f0-9]{32}")
SEAL = re.compile(r"[a-f0-9]{64}")
DEVICE = re.compile(r"[a-zA-Z0-9_-]{1,96}")
PREFIX = "/studio/v1/"
INVALID = (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)
# Bound the display-only correction to small differences between host clocks.
# This is not a grace period for RPCs, printer checks, votes or write leases.
DISPLAY_LEAD = .25


def sample_age(q, now):
    """A wall clock step or a forwarded update cannot reset a poll deadline."""
    age = max(0, now - q["stamp"])
    if "seen" in q:
        elapsed = max(0, time.monotonic() - q["seen"])
        age = max(age, q.get("initialAge", 0) + elapsed)
    return age


def prefer_telemetry(prior, candidate, gateway, now):
    """Choose a fresh dashboard observation without promoting a control route."""
    def lagging(q):
        return q and (q.get("interrupted") or sample_age(q, now) >= 6)

    return (lagging(prior) and candidate.online and candidate.sample
            and not candidate.sample.get("interrupted") and sample_age(candidate.sample, now) < 4
            and not lagging(gateway))


def display_time(q, row, now, age):
    """Translate only a subsecond lead, bounded by the actual source frame."""
    received, updated = q.get("received"), row.get("updated")
    if (received is not None and row.get("online") is True and not q.get("interrupted")
            and age < 1 and type(row.get("studioRevision")) is int
            and type(updated) in (float, int)
            and received <= now < updated <= q["stamp"] <= received + DISPLAY_LEAD):
        return received - (q["stamp"] - updated)


def forwarded_sample(value):
    # Optional passive telemetry only. A relay's own collection timestamp does
    # not describe the device. Old peers omit this and get no clock correction.
    if value is None:
        return None
    if isinstance(value, dict):
        stamp, age = value.get("at"), value.get("age")
        if (type(stamp) in (float, int) and 0 < stamp < 1e12
                and type(age) in (float, int) and 0 <= age <= 90):
            now = time.time()
            result = dict(stamp=stamp, seen=time.monotonic(), received=now,
                          initialAge=max(age, now-stamp), delay=0, gaps=0)
            # Correlation metadata only. Never use a relay's sequence for
            # direct freshness, preflight or replay protection.
            clock = value.get("clock")
            if (isinstance(clock, dict) and isinstance(clock.get("session"), str)
                    and re.fullmatch("[a-f0-9]{16}", clock["session"])
                    and type(clock.get("number")) is int and 0 < clock["number"] < 2**63):
                result["clock"] = dict(session=clock["session"], number=clock["number"])
            return result
    # Bad telemetry must not remove a valid member or give a path live status.
    return dict(stamp=0, delay=0, gaps=0, interrupted=True)


def seal(link):
    # Bind the advertised installation key to this exact route.
    return hashlib.sha256(bytes.fromhex(link["key"])).hexdigest()


@dataclass(frozen=True)
class Route:
    nodes: tuple[str, ...]  # including the origin and destination
    seal: str

    def encode(self, operation):
        return PREFIX + ".".join(self.nodes) + "/" + self.seal + operation

    def suffix(self, here):
        return Route(self.nodes[self.nodes.index(here) :], self.seal)


def parse(path):
    if not path.startswith(PREFIX):
        return None
    chain, _, rest = path[len(PREFIX) :].partition("/")
    digest, sep, operation = rest.partition("/")
    nodes = tuple(chain.split("."))
    if (
        not sep
        or not SEAL.fullmatch(digest)
        or not 3 <= len(nodes) <= MAX_HOPS + 1
        or len(nodes) != len(set(nodes))
        or not all(NODE.fullmatch(n) for n in nodes)
    ):
        return None
    return Route(nodes, digest), "/" + operation


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())


def check(cond):
    if not cond:
        raise ValueError("Invalid device route")


def display_name(fallback, detail):
    # Call only with the validated, node-bound result of peer_details.project.
    # Older gateways advertised the label saved at pairing even after a rename.
    name = detail["name"] if detail else ""
    return name if name.strip() and len(name) <= 128 else fallback


def label(value):
    check(isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable())
    return value


# The values below come from the public device model. Never spread a remote
# dictionary wholesale into another studio member's dashboard.
FIELDS = frozenset(
    """
id nodeId name kind physical studioRevision online connection updated state progress minutes layer layers
task calibration pauseReason statusCode model templateId templateName categoryId categoryLabel
interval openFrame remainingSupported manualExternal camera cameraStream jobId canReprint
queueError accepting queue jobsError ribbon media resolution message
""".split()
)
NESTED = frozenset(
    """
errors panels photoJobs materials metrics printQueue readings temperatures revision items planId taskId generation frozen
id record task seconds plate review state format label value unit precision status color
type remaining active cachedRemaining nozzle colorName materialName speed mode percent
phase filePreparation changeStep wifiDbm fanLevels part hotend aux chamber nozzles index
material diameter heatingEnabled feeding rfid amsEnvironment temperature humidity lights
chamber_light work_light promptSound printerRecording timelapse resolution firmwareUpdate
layer minutes healthAlerts tool0 tool1 bed
""".split()
)
COLLECTIONS = (
    "nextPause",
    "errors",
    "panels",
    "photoJobs",
    "materials",
    "metrics",
    "printQueue",
    "readings",
    "temperatures",
)


def clean(value, depth=0):
    check(depth <= 6)
    if isinstance(value, dict):
        return {k: clean(v, depth + 1) for k, v in value.items() if k in NESTED}
    if isinstance(value, list):
        return [clean(v, depth + 1) for v in value]
    check(
        value is None
        or isinstance(value, str)
        and len(value) <= 8192
        or isinstance(value, (int, float))
        and math.isfinite(value)
    )
    return value


def project(rows, node):
    check(isinstance(rows, list) and len(rows) <= 256)
    seen, result = set(), []
    for row in device_support.devices(rows):
        check(row["nodeId"] == node and DEVICE.fullmatch(row["id"]) and row["id"] not in seen)
        seen.add(row["id"])
        label(row["name"])
        for field in ("panels", "errors"):
            check(isinstance(row[field], list) and all(isinstance(s, str) for s in row[field]))
        device = {k: clean(v) for k, v in row.items() if k in FIELDS and not isinstance(v, (list, dict))}
        if "physical" in device:
            check(SEAL.fullmatch(device["physical"]))
        for field in COLLECTIONS:
            if field in row:
                device[field] = clean(row[field])
        result.append(device)
    return result


@dataclass
class Member:
    route: Route
    name: str
    transport: str | None
    online: bool
    rows: list
    detail: dict | None
    slicer: bool
    contact: dict | None = None
    neighbors: tuple = ()  # display only, never route or authorize from these
    sample: dict | None = None

    @property
    def node(self):
        return self.route.nodes[-1]

    def export(self):
        # A backup receipt is relative to a specific pair. It must never
        # suggest that a third machine holds a verified copy.
        detail = self.detail
        if detail:
            detail = dict(detail, receipt={}, sync={})
        result = dict(
            path=list(self.route.nodes[1:]),
            seal=self.route.seal,
            name=self.name,
            online=self.online,
            transport=self.transport,
            devices=project(self.rows, self.node),
            detail=detail or None,
            slicer=self.slicer,
            **({"contact": self.contact} if self.contact else {}),
        )
        if self.online and self.sample:
            age = 90 if self.sample.get("interrupted") else sample_age(self.sample, time.time())
            result["sample"] = dict(at=self.sample["stamp"], age=min(90, age))
            if clock := self.sample.get("clock"):
                result["sample"]["clock"] = dict(session=clock["session"], number=clock["number"])
        return result


def contact(value, digest):
    # A contact is only a candidate, never a pairing or an arbitrary URL.
    if (isinstance(value, dict) and isinstance(value.get("key"), str)
            and SEAL.fullmatch(value["key"]) and seal(value) == digest
            and isinstance(value.get("cert"), str) and 256 <= len(value["cert"]) <= 2048
            and isinstance(value.get("ip"), str) and len(value["ip"]) <= 15):
        result = {k: value[k] for k in ("key", "cert", "ip")}
        if value.get("candidate"):
            from studio_members import check_card, INVALID as INVALID_CARD
            try:
                card = check_card(value["candidate"])
                if card["key"] == value["key"]:
                    result["candidate"] = card
            except INVALID_CARD:
                pass
        return result


def neighbors(value):
    rows = value.get("neighbors")
    if not isinstance(rows, list) or len(rows) > MAX_HOSTS:
        return
    for row in rows:
        if (isinstance(row, dict) and isinstance(row.get("node"), str)
                and NODE.fullmatch(row["node"]) and isinstance(row.get("seal"), str)
                and SEAL.fullmatch(row["seal"]) and type(row.get("online")) is bool
                and row.get("transport") in ("lan", "tailscale", None)
                and (not row["online"] or row.get("transport"))):
            yield {k: row.get(k) for k in ("node", "seal", "online", "transport")}


def read_member(value, here, neighbour):
    chain = value["path"]
    check(isinstance(chain, list) and 1 <= len(chain) < MAX_HOPS)
    nodes = (here, neighbour, *chain)
    check(all(NODE.fullmatch(n) for n in nodes) and len(nodes) == len(set(nodes)))
    check(SEAL.fullmatch(value["seal"]) and type(value["online"]) is bool)
    check(value["transport"] in ("lan", "tailscale", None))
    check(not value["online"] or value["transport"])
    rows = project(value["devices"], nodes[-1])
    detail = None
    if value.get("detail"):
        try:
            detail = peer_details.project(dict(value["detail"], receipt={}, sync={}), nodes[-1], value["devices"])
        except INVALID:
            pass
    return Member(
        Route(nodes, value["seal"]),
        display_name(label(value["name"]), detail),
        value["transport"],
        value["online"],
        rows,
        detail,
        value.get("slicer") is True,
        contact(value.get("contact"), value["seal"]),
        tuple(neighbors(value)),
        forwarded_sample(value.get("sample")),
    )


class Directory:
    def __init__(self, room):
        self.room = room
        self.learned = {}
        self.revoked = set()

    @property
    def here(self):
        return self.room.identity["nodeId"]

    def receive(self, pk, value):
        # Replace, don't merge. A removed path must disappear on the next
        # successful poll, even after a malformed announcement. Presence of
        # the extension forbids falling back to an unwrapped legacy command.
        prior = self.learned.get(pk, {})
        self.learned[pk] = {}
        if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
            return
        rows = value.get("hosts")
        if not isinstance(rows, list) or len(rows) > MAX_HOSTS:
            return
        try:
            if encoded_size(value) > MAX_BYTES:
                return
        except INVALID:
            return
        link = self.room.links[pk]
        mapped = {}
        for row in rows:
            try:
                item = read_member(row, self.here, link["node"])
                if item.node in mapped:
                    return
                old = prior.get(item.node)
                if (old and item.route == old.route and old.sample and item.sample
                        and item.sample["stamp"] == old.sample["stamp"]):
                    # A new poll of the gateway is not a new device sample.
                    item.sample["initialAge"] = max(item.sample.get("initialAge", 0),
                                                     sample_age(old.sample, time.time()))
                mapped[item.node] = item
            except INVALID:
                continue
        self.learned[pk] = mapped

    def blocked(self):
        return self.revoked.union(self.room.state.get("removed", ()))

    def direct(self):
        room = self.room
        for pk, link in room.links.items():
            if pk not in room.snapshots or link["node"] in self.revoked:
                continue
            visible = room.visible.get(pk)
            online = room.connected(pk) and not room.quality.get(pk, {}).get("interrupted")
            if not online and visible and not room.trusted(pk):
                continue
            transport = ("lan" if visible.direct and visible.direct.source else "tailscale") if visible else None
            yield Member(
                Route((self.here, link["node"]), seal(link)),
                display_name(link["name"], room.details.get(pk)),
                transport,
                online,
                room.snapshots[pk],
                room.details.get(pk),
                any(c.get("capability") == "slice" for c in room.capabilities.get(pk, [])),
                getattr(room, "contacts", {}).get(pk) if online else None,
                tuple(dict(node=m.node, seal=m.route.seal, online=m.online, transport=m.transport)
                      for m in self.learned.get(pk, {}).values()
                      if len(m.route.nodes) == 3 and self.same_scope(pk, m.route.nodes)
                      and m.node not in self.blocked()) if online else (),
                room.quality.get(pk),
            )

    def management_blocker(self, path):
        """Version hints can exclude a route, never grant access to one."""
        room = self.room
        pk = next((k for k, link in room.links.items() if link["node"] == path[1]), None)
        for node in path[1:]:
            if node == path[1]:
                detail = room.details.get(pk)
            else:
                member = self.learned.get(pk, {}).get(node)
                detail = member.detail if member else None
            version = (detail or {}).get("version", "")
            if peer_details.VERSION.fullmatch(version) and tuple(map(int, version.split("."))) < (0, 31, 7):
                role = "目标主机" if node == path[-1] else "中转主机"
                return f"{role}「{detail['name']}」v{version} 不支持远程管理，请升级至 v0.31.8 或更新版本。"

    def indirect(self, *, management=False, alongside=None, telemetry=False):
        room = self.room
        if not room.available:
            return {}
        # Only a certified member may fall back around its unavailable
        # direct path. Require the same installation key and a member-only
        # chain. A local refusal, identity mismatch or old pairing still wins.
        blocked = self.blocked()
        known = {link["node"]: pk for pk, link in room.links.items()}
        candidates, identities = [], {}
        wall = time.time()

        def fresher(old, item, gateway):
            return telemetry and prefer_telemetry(old, item, room.quality.get(gateway), wall)

        for pk, members in self.learned.items():
            # A paired socket may still be in its grace period after a
            # failed poll. Do not promote its cached advertisement as the
            # live replacement for another path that failed in the same poll.
            if not room.connected(pk) or room.quality.get(pk, {}).get("interrupted"):
                continue
            for node, item in members.items():
                path = item.route.nodes
                if blocked.intersection(path) or not self.same_scope(pk, path):
                    continue
                if node in known:
                    direct = known[node]
                    link = room.links[direct]
                    if (not link.get("group") or not item.online
                            or (node != alongside and room.connected(direct)
                                and not fresher(room.quality.get(direct), item, pk))
                            or not room.can_snapshot(direct) or seal(link) != item.route.seal):
                        continue
                elif known.keys() & set(path[2:]):
                    continue
                identities.setdefault(node, set()).add(item.route.seal)
                candidates.append(item)
        # Pick a deterministic shortest live path with a valid prefix. Always
        # require the intermediate hosts in the same authenticated directory.
        # Several voters may share one failing link. In that case prefer
        # an independent first hop for an encrypted parallel read. Never
        # change the route shown by the passive subscription or a user action.
        slow = set()
        if alongside in known and room.connected(known[alongside]) and room.center:
            now = time.monotonic()
            slow = {node for node, pk in known.items() if room.center.slow_rpc.get(pk, 0) > now}
        def rank(item):
            path = item.route.nodes
            return len(path), not item.online, path[1] in slow, path

        result = {}
        for item in sorted(candidates, key=rank):
            node, path = item.node, item.route.nodes
            if len(identities[node]) != 1:
                continue
            if management and self.management_blocker(path):
                continue
            if len(path) > 3:
                parent = result.get(path[-2])
                if not parent or not parent.online or parent.route.nodes != path[:-1]:
                    continue
            if (node not in result or not result[node].online and item.online
                    or fresher(result[node].sample, item, known[path[1]])):
                result[node] = item
            if len(result) >= MAX_HOSTS:
                break
        return result

    def same_scope(self, pk, path):
        # Old explicit links keep their previous access to this host, but
        # are not a bridge into a workspace they never joined.
        if not self.room.state.get("membership"):
            return True
        group = self.room.links[pk].get("group")
        known = {v["node"]: v.get("group") for v in self.room.links.values()}
        return all(n == self.here or known.get(n) == group for n in path)

    def edges(self, visible):
        """Project only observations bound to known installations in this scope."""
        blocked = self.blocked()
        edges = {}

        def record(a, b, online, transport):
            key = tuple(sorted((a, b)))
            if a != b and (key not in edges or online and not edges[key]["online"]):
                edges[key] = {"from": a, "to": b, "online": online, "transport": transport}

        for pk, members in self.learned.items():
            if pk not in self.room.links or not self.room.connected(pk):
                continue
            for m in members.values():
                path = m.route.nodes
                if (blocked.intersection(path) or not self.same_scope(pk, path)
                        or path[1] not in visible or any(
                            (part := members.get(node)) is None or part.route.nodes != path[:i+1]
                            or visible.get(node) != part.route.seal or (i < len(path)-1 and not part.online)
                            for i, node in enumerate(path[2:], 2))):
                    continue
                record(path[-2], m.node, m.online, m.transport)
                for row in m.neighbors if m.online else ():
                    node = row["node"]
                    if (visible.get(node) == row["seal"] and node not in blocked
                            and self.same_scope(pk, (*path, node))):
                        record(m.node, node, row["online"], row["transport"])
        return list(edges.values())

    def advertise(self, pk):
        room = self.room
        hosts = []
        size = encoded_size(dict(version=1, hosts=hosts))
        if not room.connected(pk):
            return dict(version=1, hosts=hosts)
        target = room.links[pk]["node"]
        relayed = self.indirect()
        reports = []
        for member in (*self.direct(), *relayed.values()):
            # Split horizon, including indirect ancestors. Never feed an
            # advertisement back along the path we learned it from.
            if (target in member.route.nodes or len(member.route.nodes) > MAX_HOPS
                    or not self.same_scope(pk, member.route.nodes)):
                continue
            if len(member.route.nodes) == 2 and member.node in relayed:
                continue
            try:
                row = member.export()
                length = encoded_size(row) + bool(hosts)
            except INVALID:
                continue
            if size + length > MAX_BYTES:
                continue
            hosts.append(row)
            reports.append(member)
            size += length
            if len(hosts) >= MAX_HOSTS:
                break
        # Optional adjacency cannot displace device or routing data.
        known = {m.node: m.route.seal for m in reports}
        for row, member in zip(hosts, reports):
            links = [r for r in member.neighbors if known.get(r["node"]) == r["seal"]]
            if links and member.online:
                cost = encoded_size({"neighbors": links})
                if size + cost <= MAX_BYTES:
                    row["neighbors"] = links
                    size += cost
        return dict(version=1, hosts=hosts)

    def accepts(self, route, caller, *, work_origin=None):
        path = route.nodes
        if self.here not in path[1:] or self.blocked().intersection(path):
            return False
        index = path.index(self.here)
        if not self.room.connected(caller) or self.room.links[caller]["node"] != path[index - 1]:
            return False
        if not self.same_scope(caller, path):
            return False
        if index > 1:
            # Advertisements are bidirectional. A caller cannot invent an
            # origin outside its own currently authenticated branch.
            source = self.learned.get(caller, {}).get(path[0])
            if not source or not source.online:
                return False
            if work_origin is not None:
                # Compute binds the full forward path to a proof checked at
                # the destination. Each relay still checks the incoming edge
                # and the previous edge, independent of preferred return routes.
                if (work_origin["node"] != path[0] or source.route.seal != seal(work_origin)
                        or self.blocked().intersection(source.route.nodes)
                        or not self.same_scope(caller, source.route.nodes)):
                    return False
                previous = self.learned[caller].get(path[index - 2])
                prior = next((v for v in self.room.links.values() if v["node"] == path[index - 2]), None)
                if (not previous or not previous.online or not prior
                        or previous.route.seal != seal(prior)
                        or previous.route.nodes != tuple(reversed(path[index - 2:index + 1]))):
                    return False
            elif source.route.nodes != tuple(reversed(path[:index + 1])):
                return False
        return True

    def gateway(self, route, *, management=False, alongside=None):
        """Resolve an exact suffix. No on-demand address, alternate host or write retry."""
        room = self.room
        path = route.nodes
        if self.here not in path[:-1] or self.blocked().intersection(path):
            return None
        suffix = route.suffix(self.here)
        pk = next((k for k, v in room.links.items() if v["node"] == suffix.nodes[1]), None)
        if not pk or not room.connected(pk):
            return None
        if len(suffix.nodes) == 2:
            return pk if seal(room.links[pk]) == route.seal else None
        item = self.indirect(management=management, alongside=alongside).get(path[-1])
        return pk if item and item.online and item.route == suffix else None
