"""Project physical devices separately from their transport endpoints."""

import asyncio
import hashlib
import json
import re
import secrets
import time

from fastapi import HTTPException, Request

from device_support import configured

START_LOCK = "/manage/shared-device/start-lock"
HEX = re.compile(r"[a-f0-9]{64}")
CONFLICT = "其他主机正在核对或发送同一台打印机的任务。请检查打印机和两端队列后重试。"


def fingerprint(row):
    """Names, IPs, model codes and local device IDs are not physical identities."""
    for field in ("serial", "ipp_uuid"):
        value = row.get(field)
        if isinstance(value, str) and 8 <= len(value.strip()) <= 128:
            raw = "labtender-device-v1/" + field + "/" + value.strip().casefold()
            return hashlib.sha256(raw.encode()).hexdigest()


def shared_rows(rows, identities):
    return [row | ({"physical": identities[row["id"]]} if row["id"] in identities else {}) for row in rows]


def entity_id(kind, key):
    # A read alias is never the key accepted by the legacy start lock.
    return hashlib.sha256(f"labtender-view/v1/{kind}/{key}".encode()).hexdigest()


def aggregate(local, others, identities, name):
    """Keep endpoint identifiers for I/O, with one routing-independent identity."""
    rows = []
    groups = {}
    for source in (*local, *others):
        row = source.copy()
        key = row.pop("physical", None) if row.get("meshNode") else identities.get(row["id"])
        row.pop("alternateOf", None)
        row.pop("connections", None)
        # Derived authority is local. A peer cannot select a plan, an edit
        # endpoint or a history binding on the viewing installation.
        for field in ("entityId", "studioPhysical", "studioPlan", "studioHistory", "studioPending", "telemetryOnly"):
            row.pop(field, None)
        rows.append(row)
        if isinstance(key, str) and HEX.fullmatch(key):
            row["entityId"] = entity_id(row.get("kind"), key)
            groups.setdefault((row.get("kind"), key), []).append(row)
    for entries in groups.values():
        if len(entries) <= 1:
            continue
        # Reads may change path. Never rebind an in-flight physical operation.
        entries.sort(key=lambda d: (d.get("online") is False or d.get("meshOnline") is False,
                                    bool(d.get("meshNode")), bool((d.get("meshQuality") or {}).get("slow")),
                                    bool(d.get("meshVia")), d["id"]))
        connections = []
        for d in entries:
            q = d.get("printQueue")
            items = q.get("items") if isinstance(q, dict) else None
            connections.append(
                dict(
                    id=d["id"],
                    host=d.get("meshHost") or name,
                    local=not d.get("meshNode"),
                    online=d.get("online") is True,
                    waiting=len(items) if isinstance(items, list) else None,
                )
            )
        for d in entries:
            d["connections"] = connections
            if d is not entries[0]:
                d["alternateOf"] = entries[0]["id"]
    return rows


class SharedDevices:
    """Legacy guard, used only outside a certified workspace plan.

    A connected duplicate must acknowledge
    before transfer and again before publish. Lost acknowledgements stop the start.
    A host that is entirely offline cannot participate in a distributed lock.
    """

    def __init__(self, room, config, service):
        self.room, self.config, self.service = room, config, service
        self.holds = {}

    def identities(self):
        return {
            d["id"]: key
            for d in configured(self.config)
            if d.get("enabled", True) and (key := fingerprint(d))
        } | (self.room.center.devices.identities() if getattr(self.room, "center", None) else {})

    def duplicates(self, key):
        peers = {
            pk
            for pk, rows in self.room.snapshots.items()
            if self.room.connected(pk) and any(d.get("physical") == key for d in rows)
        }
        studio = getattr(self.room, "studio", None)
        if studio:
            members = getattr(self.room, "members", studio.indirect)
            peers.update(m.route for m in members().values()
                         if m.online and any(d.get("physical") == key for d in m.rows))
        return peers

    def held(self, key):
        self.holds = {k: v for k, v in self.holds.items() if v[2] > time.monotonic()}
        return self.holds.get(key)

    def lease(self, device):
        key = self.identities().get(device)
        if not key:
            return
        if self.held(key):
            raise HTTPException(409, CONFLICT)
        return Lease(self, key, self.duplicates(key))

    def receive(self, pk, data):
        if not isinstance(data, dict) or set(data) != {"token", "key", "action"}:
            raise HTTPException(400)
        key, token, action = data["key"], data["token"], data["action"]
        if (
            not isinstance(key, str)
            or not HEX.fullmatch(key)
            or not isinstance(token, str)
            or not HEX.fullmatch(token)
            or action not in ("reserve", "check", "cancel", "sent")
        ):
            raise HTTPException(400)
        device = next((d for d, k in self.identities().items() if k == key), None)
        prior = self.held(key)
        same = prior and prior[:2] == (pk, token)
        if action in ("cancel", "sent"):
            if same:
                if action == "cancel":
                    self.holds.pop(key)
                else:
                    self.holds[key] = (pk, token, time.monotonic() + 90)
            return {"ok": True}
        if (
            not device
            or (prior and not same)
            or (action == "check" and not same)
            or device in self.service.busy
            or self.service.lock.locked()
            or self.service.history.error
            or self.service.history.reprint_pending(device)
        ):
            raise HTTPException(409, CONFLICT)
        self.holds[key] = (pk, token, time.monotonic() + 300)
        return {"ok": True}

    def install(self, admin):
        import mesh

        @admin.post(START_LOCK)
        async def coordinate(req: Request):
            if mesh.CALLER not in req.scope or mesh.TUNNEL not in req.scope:
                raise HTTPException(403)
            return self.receive(req.scope[mesh.CALLER], await mesh.settings_body(req, limit=512))


class Lease:
    def __init__(self, shared, key, peers):
        self.shared, self.key, self.peers = shared, key, peers
        self.token = secrets.token_hex(32)
        self.sent = False
        self.attempted = False

    async def request(self, pk, action):
        data = json.dumps(dict(key=self.key, token=self.token, action=action)).encode()
        try:
            async with asyncio.timeout(6):
                result = await self.shared.room.file_request(pk, START_LOCK, 512, body=data)
                return json.loads(result) == {"ok": True}
        except (HTTPException, OSError, TimeoutError, ValueError):
            return False

    def ensure_peers(self):
        if self.shared.duplicates(self.key) != self.peers:
            raise HTTPException(409, CONFLICT)

    async def check(self, action):
        self.ensure_peers()
        if action == "reserve":
            self.attempted = True
        if self.peers:
            if not all(await asyncio.gather(*(self.request(pk, action) for pk in self.peers))):
                raise HTTPException(409, CONFLICT)
            self.ensure_peers()

    async def close(self):
        if self.peers and self.attempted:
            await asyncio.gather(
                *(self.request(pk, "sent" if self.sent else "cancel") for pk in self.peers)
            )
