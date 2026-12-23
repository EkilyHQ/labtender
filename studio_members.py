"""Equal studio membership. No privileged founder or always-on coordinator.

An installation's transport key is never shared. A separate signing key certifies
its public contact card and its membership decisions. Invitations carry a
recipient-encrypted copy of the signed history, never a reusable room secret.
"""
import base64
import hashlib
import ipaddress
import json
import re
import secrets
import time

from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException

import studio_mesh as studio

INVALID = studio.INVALID + (InvalidSignature, InvalidToken)
TOKEN = re.compile("[a-zA-Z0-9_-]{1,96}")
OVERLAY = ipaddress.IPv4Network("100.64.0.0/10")
MAX_EVENTS = 128
MAX_LOG = 160 * 1024
MAX_PACKET = 256 * 1024
LIFETIME = 15 * 60
NOTICE = "application/vnd.labtender.membership-removed"


def require(ok):
    if not ok:
        raise ValueError("Invalid workspace identity or decision")


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def raw(key):
    return key.public_key().public_bytes_raw()


def derive(secret, domain):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=b"labtender/workspace/v1/" + domain).derive(secret)


def signer(key):
    return Ed25519PrivateKey.from_private_bytes(derive(key.private_bytes_raw(), b"signing"))


def signed(secret, domain, body):
    sig = secret.sign(b"labtender/" + domain + b"/1\0" + canonical(body))
    return dict(body, signature=sig.hex())


def verify(public, domain, value):
    body = value.copy()
    sig = body.pop("signature")
    require(len(sig) == 128 and sig == sig.lower() and studio.SEAL.fullmatch(public))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
        bytes.fromhex(sig), b"labtender/" + domain + b"/1\0" + canonical(body))


def check_card(card):
    require(set(card) == {"id", "owner", "node", "name", "key", "signing", "overlay", "signature"})
    require(TOKEN.fullmatch(card["id"]) and TOKEN.fullmatch(card["owner"])
            and studio.NODE.fullmatch(card["node"]) and studio.SEAL.fullmatch(card["key"])
            and not card["id"].startswith("fast_"))
    if card["owner"] == "local" or card["id"].startswith("lan_"):
        require(card["owner"] == "local" and card["id"] == "lan_" + card["node"])
    require(isinstance(card["overlay"], str) and
            (not card["overlay"] or ipaddress.IPv4Address(card["overlay"]) in OVERLAY))
    studio.label(card["name"])
    verify(card["signing"], b"identity", card)
    return card


def identity(card):
    return (card["id"], card["owner"], card["node"], card["key"], card["signing"])


def fingerprint(card):
    return digest(identity(card))[:20].upper()


def summary(card):
    return dict(node=card["node"], name=card["name"], fingerprint=fingerprint(card))


def encode_card(card):
    return "LT1." + base64.urlsafe_b64encode(canonical(card)).decode()


def decode_card(code):
    require(isinstance(code, str) and code.startswith("LT1.") and len(code) <= 2048)
    return check_card(json.loads(base64.b64decode(code[4:], altchars=b"-_", validate=True)))


class Ledger:
    """A bounded, content-addressed DAG. Parents bind decisions to the
    signer's causal view. Deleting the founder does not invalidate old grants.
    A ban is permanent for that key, including across stale merges and restarts.
    """
    def __init__(self, events):
        require(isinstance(events, list) and 1 <= len(events) <= MAX_EVENTS
                and len(canonical(events)) <= MAX_LOG)
        self.events, self.past, self.heads = {}, {}, set()
        self.bans = {}
        self.cards = {}
        self.grants = {}
        for row in events:
            self.append(row)
        self.active = self.roster(self.events.keys())
        self.version = digest(sorted(self.heads))

    def roster(self, history):
        return {k: self.cards[k] for k in sorted(self.authority(history))}

    def authority(self, history):
        # A departing signer cannot extend a stale branch with fresh grants.
        # Keep decisions observed by the revoker. Unrelated concurrent joins
        # by remaining members are unaffected.
        cuts = {}
        for eid in history:
            if eid in self.bans:
                cuts.setdefault(self.bans[eid], []).append(self.past[eid])
        admitted = {}
        for eid, author in self.grants.items():
            if eid not in history:
                continue
            # The author must have known a surviving grant at the time of
            # the action. A concurrent invitation on an independent branch
            # cannot legitimize old actions just because it arrived first.
            if author and (self.past[eid].isdisjoint(admitted.get(author, ())) or
                           any(eid not in seen for seen in cuts.get(author, []))):
                continue
            admitted.setdefault(self.events[eid]["card"]["signing"], set()).add(eid)
        return {key: ids for key, ids in admitted.items() if key not in cuts}

    def append(self, row):
        eid = digest(row)
        require(eid not in self.events)
        op = row["op"]
        if not self.events:
            require(op == "create" and set(row) == {"op", "seed", "card", "signature"}
                    and studio.NODE.fullmatch(row["seed"]))
            author = None
            parents, previous = [], set()
            self.group = eid
            verify(row["card"]["signing"], b"decision", row)
        else:
            require(op in ("invite", "remove") and row["group"] == self.group)
            require(set(row) == {"op", "by", "group", "parents", "signature",
                                 "card" if op == "invite" else "target"})
            parents = row["parents"]
            require(isinstance(parents, list) and parents and parents == sorted(set(parents)))
            previous = set(parents)
            for parent in parents:
                previous.update(self.past[parent])
            voters = self.roster(previous)
            author = row["by"]
            require(author in voters)
            verify(author, b"decision", row)
        if op == "remove":
            require(row["target"] in voters and row["target"] != author)
            self.bans[eid] = row["target"]
        else:
            card = check_card(row["card"])
            key = card["signing"]
            if key in self.cards:
                require(identity(card) == identity(self.cards[key]))
            if author:
                require(key not in voters and
                        not any(self.bans.get(h) == key for h in previous))
            # Two concurrent invitations can carry different display names
            # or routing hints for the exact same key. Merge in either order.
            if key not in self.cards or digest(card) < digest(self.cards[key]):
                self.cards[key] = card
            self.grants[eid] = author
        self.events[eid] = row
        self.past[eid] = previous
        self.heads.difference_update(parents)
        self.heads.add(eid)

    def rows(self):
        return list(self.events.values())

    def decide(self, key, **fields):
        row = signed(key, b"decision", dict(group=self.group, by=raw(key).hex(),
                                            parents=sorted(self.heads), **fields))
        return Ledger([*self.rows(), row])

    def merge(self, events):
        require(isinstance(events, list) and 0 < len(events) <= MAX_EVENTS
                and digest(events[0]) == self.group and len(canonical(events)) <= MAX_LOG)
        extra = [row for row in events if digest(row) not in self.events]
        if not extra:
            return self
        merged = Ledger(self.rows() + extra)
        # Retain defunct grants as signed ancestry so subsequent decisions
        # by *other* members can converge. Never let that dormant branch
        # remove anyone after a local revocation, even via a new invitee.
        allowed = merged.authority(self.events.keys() | merged.grants.keys())
        for row in extra:
            if row["op"] == "remove":
                require(not merged.past[digest(row)].isdisjoint(allowed.get(row["by"], ())))
        return merged


def envelope_key(private, public):
    shared = private.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(public)))
    return Fernet(base64.urlsafe_b64encode(derive(shared, b"welcome")))


def invite(private, recipient, ledger):
    token = envelope_key(private, recipient["key"]).encrypt(canonical({
        "events": ledger.rows(), "from": raw(signer(private)).hex(), "to": recipient["signing"],
    }))
    return "LTW1." + raw(private).hex() + "." + token.decode()


def open_invite(private, ticket, *, group=None):
    require(isinstance(ticket, str) and len(ticket) <= MAX_PACKET)
    prefix, peer, encrypted = ticket.split(".")
    require(prefix == "LTW1" and studio.SEAL.fullmatch(peer))
    body = json.loads(envelope_key(private, peer).decrypt(encrypted.encode(), ttl=LIFETIME))
    require(body["to"] == raw(signer(private)).hex())
    events = body["events"]
    if group:
        require(isinstance(events, list) and events and digest(events[0]) == group)
    ledger = Ledger(events)
    require(ledger.active[body["to"]]["key"] == raw(private).hex()
            and ledger.active[body["from"]]["key"] == peer and peer != raw(private).hex())
    return ledger, ledger.active[body["from"]]


class Membership:
    def __init__(self, room):
        self.room = room
        self.log = None
        self.invalid = False
        try:
            if "membership" in room.state:
                log = Ledger(room.state["membership"])
                self.verify_links(log)
                self.log = log
            else:
                require(not any("group" in link for link in room.links.values()))
        except INVALID:
            # Don't take the printer collector down or silently downgrade to
            # legacy pairing. Leave the original file intact for recovery.
            self.invalid = True
            room.state = room.state | {"links": {}}
        self.card_cache = None
        self.known = {}
        self.inbox = {}
        self.tickets = {}
        self.versions = {}
        self.problem = ""
        self.notices = {}
        self.next_introduction = {}
        self.inflight = set()

    def verify_links(self, log):
        """Only use saved transport links bound to the verified roster."""
        room = self.room
        me = raw(signer(room.key)).hex()
        require(identity(log.cards[me]) == (*room.state["host"], raw(room.key).hex(), me))
        active = log.active if me in log.active else {}
        expected = {c["id"]: c for key, c in active.items()
                    if key != me and c["node"] not in room.state.get("removed", ())}
        nodes = {c["node"] for c in log.cards.values()}
        keys = {c["key"] for c in log.cards.values()}
        for pk, link in room.links.items():
            if "group" not in link:
                require(link["node"] not in nodes and link["key"] not in keys)
                continue
            card = expected.pop(pk)
            require(link["group"] == log.group and
                    all(link[k] == card[k] for k in ("node", "owner", "key")))
        require(not expected)

    def introduction(self, key):
        if not self.log or not self.room.available or self.card()["signing"] not in self.log.active:
            return
        now = time.monotonic()
        if self.next_introduction.get(key, 0) > now:
            return
        for c in self.log.active.values():
            if c["key"] == key and c["node"] not in self.room.state.get("removed", ()):
                self.next_introduction[key] = now + 45
                return self.ticket(c).encode()

    def learn(self, packet, key):
        """Catch up a stale member if the inviter has since gone offline.
        No bootstrap from an untrusted group and no authorization by address.
        """
        if not self.log or not self.room.available or self.card()["signing"] not in self.log.active:
            return False
        try:
            remote, by = open_invite(self.room.key, packet.decode("ascii"), group=self.log.group)
            require(by["key"] == key and by["node"] not in self.room.state.get("removed", ()))
            merged = self.log.merge(remote.rows())
            require(by["signing"] in merged.active and self.card()["signing"] in merged.active)
            if merged is not self.log:
                self.apply(merged)
            if remote.version == merged.version:
                self.versions[by["id"]] = merged.version
            return True
        except (OSError, *INVALID):
            return False

    def notice(self, key):
        """A removed peer learns only the decision and its causal past.
        Never expose an update made after removal, even to an old member.
        """
        if not self.log or not self.room.available or not key:
            return
        if key in self.notices:
            return self.notices[key]
        for eid, target in self.log.bans.items():
            if self.log.cards[target]["key"] == key:
                rows = [v for k, v in self.log.events.items() if k == eid or k in self.log.past[eid]]
                packet = envelope_key(self.room.key, key).encrypt(canonical({"withdrawal": rows}))
                self.notices[key] = packet
                return packet

    async def receive_notice(self, key, response):
        if (self.log is None or response.headers.get("content-type") != NOTICE
                or response.headers.get("content-encoding")):
            return
        data = bytearray()
        async for part in response.aiter_bytes():
            if len(data) + len(part) > MAX_PACKET:
                return
            data.extend(part)
        if self.room.workspace is not self or not self.room.available:
            return
        try:
            rows = json.loads(envelope_key(self.room.key, key).decrypt(bytes(data)))["withdrawal"]
            new = self.log.merge(rows)
            me = self.card()["signing"]
            if new is not self.log and me in new.bans.values():
                self.apply(new)
        except INVALID:
            return
        except OSError:
            self.problem = "移出通知未能保存，正在重试。"

    def card(self):
        r = self.room
        if not r.available:
            return
        address = r.tail.ip if r.tail else r.surge_ip if r.tailscale_proxy else ""
        if address and ipaddress.IPv4Address(address) not in OVERLAY:
            address = ""
        name = r.identity.get("name") or r.here.name or "Labtender"
        if not name.isprintable():
            name = "Labtender"
        values = (r.key, tuple(r.state["host"]), name, address)
        if not self.card_cache or self.card_cache[0] != values:
            secret = signer(r.key)
            pk, owner, node = r.state["host"]
            c = signed(secret, b"identity", dict(id=pk, owner=owner, node=node,
                name=name[:128], overlay=address or "", key=raw(r.key).hex(), signing=raw(secret).hex()))
            self.card_cache = values, check_card(c)
        return self.card_cache[1]

    def ticket(self, target, *, renew=False):
        now = time.monotonic()
        key = target["key"]
        if renew or self.tickets.get(key, (0,))[0] <= now:
            self.tickets[key] = now + 300, invite(self.room.key, target, self.log)
        return self.tickets[key][1]

    def hello(self, headers):
        # Only send an encrypted welcome to the installation named by a
        # signed grant. Legacy hello readers have a 1 KiB buffer.
        if headers.get("x-lab-members") not in ("1", "2") or not self.room.available:
            return {}
        card = self.card()
        if self.log:
            if headers.get("x-lab-members") != "1":
                return {}
            key = headers.get("x-lab-key")
            for c in self.log.active.values():
                if (c["key"] == key and key != card["key"] and card["signing"] in self.log.active
                        and c["node"] not in self.room.state.get("removed", ())):
                    return {"welcome": self.ticket(c)}
            return {}
        # An unknown campus neighbour must never learn our tailnet address.
        if time.monotonic() > self.room.search_until:
            return {}
        if card["overlay"]:
            card = signed(signer(self.room.key), b"identity",
                          {k: v for k, v in dict(card, overlay="").items() if k != "signature"})
        return {"candidate": card}

    def observe(self, data, pk, owner, node, key):
        # Discovery is never an authorization decision. Stale discoveries
        # must not consume the bounded inbox on a busy public network.
        now = time.monotonic()
        self.known = {k: v for k, v in self.known.items() if now - v[0] < 30}
        self.inbox = {k: v for k, v in self.inbox.items() if now - v[2] < 600}
        if data.get("candidate") and self.log:
            try:
                c = check_card(data["candidate"])
                require(identity(c)[:4] == (pk, owner, node, key))
                if len(self.known) < studio.MAX_HOSTS or node in self.known:
                    old = self.known.get(node)
                    if not old or c["overlay"] or not old[1]["overlay"] or identity(old[1]) != identity(c):
                        self.known[node] = time.monotonic(), c
            except INVALID:
                pass
        if not self.log and (code := data.get("welcome")) and isinstance(code, str):
            if self.inbox.get(key, (None,))[0] == code or len(self.inbox) >= 8 and key not in self.inbox:
                return
            try:
                log, by = open_invite(self.room.key, code)
                require(identity(by)[:4] == (pk, owner, node, key))
                self.inbox[key] = code, self.preview(log, by), time.monotonic()
            except INVALID:
                pass

    def advertisement(self, pk):
        link = self.room.links[pk]
        if not self.log:
            return {"candidate": self.card()}
        if link.get("group") == self.log.group:
            # A LAN discovery card omits the overlay address. Inside the
            # authenticated group only, forward a signed current route hint.
            doc = {"membershipVersion": self.log.version, "candidate": self.card()}
            if self.versions.get(pk) != self.log.version:
                doc["membership"] = self.log.rows()
            return doc
        return {}

    def receive(self, pk, link, data):
        if not self.log or link.get("group") != self.log.group:
            self.observe(data, pk, link["owner"], link["node"], link["key"])
            return
        events = data.get("membership")
        if not events:
            if data.get("membershipVersion") == self.log.version:
                self.versions[pk] = self.log.version
            else:
                self.versions.pop(pk, None)
            return
        try:
            require(isinstance(events, list) and len(events) <= MAX_EVENTS)
            new = self.log.merge(events)
            if new is not self.log:
                self.apply(new)
            if data.get("membershipVersion") == self.log.version:
                self.versions[pk] = self.log.version
            else:
                self.versions.pop(pk, None)
        except (HTTPException, OSError):
            self.problem = "成员名单未能保存，将在下次连接时重试。"
        except INVALID:
            self.problem = "收到无法验证的成员变更，已保留本机名单。"

    def preview(self, log, by):
        require(identity(log.active[self.card()["signing"]]) == identity(self.card()))
        return dict(group=log.group, version=log.version, by=summary(by),
                    members=[summary(c) for c in log.active.values()])

    def route_hint(self, pk, contact):
        # The contact parser has verified its signature. Bind it to the
        # member's full certified identity, not the gateway's chosen IP.
        card = contact.get("candidate")
        if not card or not self.log or not card["overlay"]:
            return
        known = self.log.active.get(card["signing"])
        if (known and identity(known) == identity(card) and card["id"] == pk
                and card["key"] == contact["key"] and card["overlay"] == contact["ip"]):
            return card["overlay"]

    def member_status(self, card, relays):
        """Bind the displayed route to the same verified roster snapshot."""
        room = self.room
        row = summary(card)
        pk = card["id"]
        if pk == room.here.id:
            return row
        link = room.links.get(pk)
        if not link or link.get("group") != self.log.group or link["key"] != card["key"]:
            return dict(row, online=False)
        if room.connected(pk):
            peer = room.visible[pk]
            return dict(row, online=True, name=studio.display_name(row["name"], room.details.get(pk)),
                        transport="lan" if peer.direct and peer.direct.source else "tailscale")
        relay = relays.get(card["node"])
        if relay and relay.online:
            return dict(row, online=True, name=relay.name, via=relay.route.nodes[-2])
        return dict(row, online=False)

    def status(self):
        card = self.card()
        if not card:
            return None
        state = dict(local=summary(card), problem=self.problem)
        now = time.monotonic()
        if not self.log:
            return dict(state, code=encode_card(card),
                        invitations=[dict(info, id=k) for k, (_, info, t) in self.inbox.items()
                                     if now - t < 600])
        peers = self.log.active
        if card["signing"] in peers and not self.problem:
            blocked = [c["name"] for c in peers.values()
                       if c["node"] in self.room.state.get("removed", ())]
            if blocked:
                state["problem"] = "本机此前已解除配对，仍拒绝连接：" + "、".join(blocked)
        candidates = {n: c for n, (t, c) in self.known.items() if now - t < 30}
        relays = self.room.studio.indirect()
        for row in relays.values():
            if row.online and row.contact and (c := row.contact.get("candidate")) and c["node"] == row.node:
                candidates[row.node] = c
        known = {c["node"] for c in peers.values()}
        if getattr(self.room, "center", None):
            state["sharing"] = self.room.center.sharing()
        return dict(state, group=self.log.group, version=self.log.version,
                    revoked=card["signing"] not in peers,
                    members=[self.member_status(c, relays) for c in peers.values()],
                    candidates=[dict(summary(c), code=encode_card(c)) for n, c in candidates.items()
                                if n not in known and n not in self.room.studio.blocked()])

    def apply(self, log):
        """Persist membership, link identities and removals in one atomic write."""
        room = self.room
        me = self.card()
        require(identity(log.cards[me["signing"]]) == identity(me))
        active = log.active if me["signing"] in log.active else {}
        removed = set(room.state.get("removed", ()))
        # A host may be admitted again only with a fresh installation key
        # and an explicit new decision. Never silently retarget an old pairing.
        revoked = [c for k, c in log.cards.items() if k not in active]
        removed.update(c["node"] for c in revoked)
        revoked_keys = {c["key"] for c in revoked}
        links = {pk: v for pk, v in room.links.items()
                 if not v.get("group") and v["node"] not in removed and v["key"] not in revoked_keys}
        for field in ("id", "node", "key"):
            require(len({c[field] for c in active.values()}) == len(active))
        for c in active.values():
            room.key.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(c["key"])))
            if c["node"] == me["node"]:
                removed.discard(me["node"])
                continue
            pk = c["id"]
            old = room.links.get(pk)
            # An offline host may learn a signed removal and the explicitly
            # authorized replacement key together. Never carry the retired
            # key's cache, route or outstanding operations to its replacement.
            if old and old.get("group") == log.group and old["key"] in revoked_keys:
                old = None
            require(c["key"] not in revoked_keys)
            # A local unpair must not stall revocations for *other* members.
            # Keep its node blocked both directly and via the directory.
            if (c["node"] in room.state.get("removed", ()) and not
                    any(v["node"] == c["node"] and v["key"] != c["key"] for v in revoked)):
                continue
            require(not any(k != pk and (v["node"] == c["node"] or v["key"] == c["key"])
                            for k, v in links.items()))
            if old:
                require((old["owner"], old["node"], old["key"]) == (c["owner"], c["node"], c["key"]))
            if old and old.get("group") == log.group:
                links[pk] = old
            else:
                link = {k: c[k] for k in ("owner", "node", "key", "name")}
                link.update(group=log.group, cacheEpoch=secrets.token_hex(16))
                if c["overlay"]:
                    link["overlay"] = c["overlay"]
                if old:
                    link.update(old, group=log.group)
                links[pk] = link
            removed.discard(c["node"])
        new = room.state | dict(membership=log.rows(), links=links, removed=sorted(removed))
        room.persist(room.path, new)
        prior = room.links
        room.state = new
        self.log = log
        if getattr(room, "center", None):
            room.center.refresh()
        self.tickets.clear()
        self.next_introduction.clear()
        self.versions.clear()
        self.inbox.clear()
        self.problem = ""
        for pk, old in prior.items():
            if links.get(pk) is not old:
                room.forget(pk)
                room.contacts.pop(pk, None)
                room.reverse_hints.pop(pk, None)
                room.routes.pop(pk, None)
        for node in removed | {c["node"] for c in log.cards.values()}:
            room.shortcuts.pop(node, None)
            room.next_attempt.pop(node, None)
        if room.plugins:
            room.plugins.prune()
            room.plugins.center_peers.intersection_update(links)
            room.plugins.scheduler.notify()
        room.refresh_routes()
        room.next_search = room.next_alias_search = 0
        room.wake.set()

    def change(self, data):
        if not self.room.available:
            raise HTTPException(409, "请先开启发现并检查本机网络身份")
        try:
            return self.edit(data)
        except OSError:
            raise HTTPException(503, "无法保存工作室成员设置") from None
        except INVALID:
            raise HTTPException(400, "身份码或邀请无效、已过期，或与现有身份冲突") from None

    def edit(self, data):
        action = data.get("action")
        card = self.card()
        secret = signer(self.room.key)
        if action == "create" and not self.log and set(data) == {"action", "fingerprint"}:
            require(fingerprint(card) == data["fingerprint"])
            self.apply(Ledger([signed(secret, b"decision", dict(
                op="create", seed=secrets.token_hex(16), card=card))]))
        elif action in ("preview", "join") and not self.log:
            code = data.get("code") or self.inbox[data["id"]][0]
            ledger, by = open_invite(self.room.key, code)
            preview = self.preview(ledger, by)
            if action == "preview":
                return preview
            require(data["group"] == ledger.group and data["version"] == ledger.version)
            self.apply(ledger)
        elif self.log and card["signing"] in self.log.active:
            if data.get("version") != self.log.version or data.get("group") != self.log.group:
                raise HTTPException(409, "成员名单已变化，请刷新后重新核对")
            if action in ("inspect", "invite"):
                other = decode_card(data["code"])
                require(other["node"] != card["node"] and other["signing"] not in self.log.cards)
                self.room.key.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(other["key"])))
                if (other["node"] in self.room.state.get("removed", ()) and not
                        any(c["node"] == other["node"] and c["key"] != other["key"]
                            for c in self.log.cards.values())):
                    raise HTTPException(409, "本机已解除与这台主机的配对，请先核实其身份")
                if action == "inspect":
                    return summary(other)
                require(data["fingerprint"] == fingerprint(other))
                if len(self.log.active) >= 13 or len(self.log.events) >= MAX_EVENTS - len(self.log.active):
                    raise HTTPException(409, "工作室已达成员或变更上限，已保留移出成员所需的空间")
                self.apply(self.log.decide(secret, op="invite", card=other))
                return dict(ticket=self.ticket(other))
            elif action in ("remove", "ticket"):
                other, = [c for c in self.log.active.values() if c["node"] == data["node"]]
                require(other["node"] != card["node"]
                        and fingerprint(other) == data["fingerprint"])
                if action == "ticket":
                    if other["node"] in self.room.state.get("removed", ()):
                        raise HTTPException(409, "本机已解除与这台主机的配对")
                    return dict(ticket=self.ticket(other, renew=True))
                self.apply(self.log.decide(secret, op="remove", target=other["signing"]))
            else:
                raise HTTPException(400, "无效的成员操作")
        else:
            raise HTTPException(409, "请核对本机是否已加入工作室")
        return {"ok": True}
