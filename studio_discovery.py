"""Workspace add-device sessions, separate from the ambient monitoring service.

Only a local operator opens a search. A signed member request runs one local
survey, never another fan-out. Offers are short-lived, bound to both ends,
the survey, membership, the device hint and the exact template revision.
"""
import asyncio
import ipaddress
import json
import re
import secrets
import time
from dataclasses import dataclass

from fastapi import HTTPException
from starlette.responses import JSONResponse

import lan_discovery
import studio_members as sm
from device_adapters import DRIVERS
from shared_devices import fingerprint, HEX
from studio_plans import Conflict

EXPIRED = "设备信息已变化，请重新查找并选择设备。"
UNCERTAIN = "未能确认添加结果，请先查看设备列表。"
UNAVAILABLE = "暂时无法验证设备，请重新查找。"
TTL = 180
MAX_OFFERS = 512


def check(test, message=EXPIRED):
    if not test:
        raise HTTPException(409, message)


def physical(hint):
    if hint["driver"] == "bambu":
        return fingerprint(hint)
    if hint["driver"] == "ipp":
        return hint.get("physicalHint")


def public(hint):
    """Whitelist both incoming and outgoing discovery fields."""
    driver = hint["driver"]
    check(driver in DRIVERS)
    ip = ipaddress.IPv4Address(hint["host"])
    check(str(ip) == hint["host"] and ip.is_private and not (
        ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified))
    row = dict(driver=driver, host=str(ip))
    for k in ("name", "model"):
        v = hint.get(k, "")
        check(isinstance(v, str) and len(v) <= 192 and (not v or v.isprintable()))
        row[k] = v
    ids = hint["templates"]
    check(isinstance(ids, list) and len(ids) <= 128 and all(
        isinstance(t, str) and t.isprintable() and 0 < len(t) <= 192 for t in ids))
    row["templates"] = ids
    if driver == "bambu":
        check(re.fullmatch(r"[a-zA-Z0-9]{8,32}", hint["serial"]))
        row["serial"] = hint["serial"]
    if driver == "ipp" and hint.get("physicalHint"):
        check(HEX.fullmatch(hint["physicalHint"]))
        row["physicalHint"] = hint["physicalHint"]
    if driver == "http-json":
        check(type(hint["port"]) is int and 1 <= hint["port"] <= 65535)
        row["port"] = hint["port"]
    return row


@dataclass
class Offer:
    who: str
    hint: dict
    expires: float
    version: str
    epoch: int
    token: str


class Discovery:
    methods = {"find-devices", "add-device"}

    def __init__(self, center, nearby, templates, version, change):
        self.c, self.nearby = center, nearby
        self.templates, self.version, self.change = templates, version, change
        self.issued, self.choices, self.jobs, self.answers = {}, {}, {}, {}
        self.scope = None
        self.started = None
        self.salt = secrets.token_hex(32)

    def clear(self):
        for job in self.jobs.values():
            job.cancel()
        self.jobs.clear()
        self.issued.clear()
        self.choices.clear()
        self.answers.clear()
        self.scope = None
        self.started = None

    def align(self, scope):
        if self.scope != scope:
            self.clear()
            self.scope = scope

    def current(self):
        c = self.c
        if c.clean() and not c.room.paused:
            return c.channel, c.state.epoch, self.version()

    def remember(self, table, who, hint, token):
        now = time.monotonic()
        for key in list(table):
            if table[key].expires <= now:
                table.pop(key)
        epoch, version = self.c.state.epoch, self.version()
        key = sm.digest([self.salt, self.c.log.version, epoch, version, who, token, hint])
        if key in table:
            table[key].expires = now + TTL
            return key
        if key not in table and len(table) >= MAX_OFFERS:
            table.pop(next(iter(table)))
        table[key] = Offer(who, dict(hint), now + TTL, version, epoch, token)
        return key

    def known(self):
        c = self.c
        return (set(c.state.devices) | set(c.devices.configured()) |
                {row.get("physical") for row in c.room.devices(dashboard=True) if row.get("physical")})

    async def survey(self, who, refresh):
        scope = self.current()
        check(scope and type(refresh) is bool)
        specs = self.templates()
        batch = await self.nearby.search(self.c.config, specs, refresh)
        check(scope == self.current())
        items = []
        for hint in batch["devices"][:24]:
            try:
                row = public(hint)
                token = self.remember(self.issued, who, row, "")
                items.append(dict(hint=row, token=token))
            except (HTTPException, ValueError, KeyError, TypeError):
                continue
        return dict(devices=items, scanning=bool(batch["scanning"]), epoch=scope[1])

    def peers(self):
        c = self.c
        return {who for who in c.state.active(c.log) - {c.me}
                if (pk := c.peer(who)) and c.room.replica_target(pk)}

    async def poll(self, who, scope, refresh):
        try:
            result = await self.c.call(who, "find-devices", dict(refresh=refresh, epoch=scope[1]), timeout=7)
            if (scope == self.current() and self.jobs.get(who) is asyncio.current_task()
                    and who in self.peers() and isinstance(result, dict) and result.get("epoch") == scope[1]
                    and isinstance(result.get("devices"), list) and len(result["devices"]) <= 24
                    and type(result.get("scanning")) is bool):
                self.answers[who] = result, time.monotonic()
        except (ValueError, KeyError, TypeError, HTTPException, OSError, TimeoutError):
            # One unreachable member must not hide another member's results.
            pass

    async def search(self, refresh):
        c, scope = self.c, self.current()
        if not scope:
            self.clear()
            return await self.nearby.search(c.config, self.templates(), refresh)
        self.align(scope)
        now = time.monotonic()
        # The LAN survey has its own 30 s cache. A slow VPN reply should finish
        # this round, not trigger a fresh round on every browser poll.
        if self.started is None or now - self.started >= (2 if refresh else 30):
            self.started = now
            for job in self.jobs.values():
                job.cancel()
            self.jobs.clear()
            self.answers.clear()
        scanning = now - self.started < 18
        peers = self.peers()
        for who in self.jobs.keys() - peers:
            self.jobs.pop(who).cancel()
            self.answers.pop(who, None)
        for who in peers:
            job = self.jobs.get(who)
            answer = self.answers.get(who)
            if job is None or (scanning and job.done() and answer and answer[0]["scanning"]):
                self.jobs[who] = asyncio.create_task(self.poll(who, scope, refresh))
        local = await self.survey(c.me, refresh)
        if self.jobs:
            await asyncio.wait(list(self.jobs.values()), timeout=0.3)
        check(scope == self.current())
        replies = [(c.me, local)]
        for who in sorted(peers & self.peers()):
            if who in self.answers:
                replies.append((who, self.answers[who][0]))
        scanning = scanning and (any(r["scanning"] for _, r in replies)
                                 or any(not j.done() for j in self.jobs.values()))
        found, known, specs = {}, self.known(), self.templates()
        for who, batch in replies:
            for item in batch["devices"]:
                try:
                    row = public(item["hint"])
                    token = item["token"]
                    check(HEX.fullmatch(token))
                    key = physical(row)
                    if key and key in known:
                        continue
                    # Equal addresses on different LANs do not identify a
                    # device. With no serial/UUID retain separate sightings.
                    key = key or (who, token)
                    if key in found:
                        continue
                    allowed = [t for t in row["templates"] if t in specs and specs[t]["driver"] == row["driver"]]
                    if row["templates"] and not allowed:
                        continue
                    choice = self.remember(self.choices, who, row, token)
                    row.pop("physicalHint", None)
                    found[key] = dict(row, templates=allowed, discoveryToken=choice)
                except (HTTPException, ValueError, KeyError, TypeError):
                    continue
        return dict(devices=list(found.values()), scanning=scanning, unavailable=[], studio=True)

    def validate(self, table, token, data):
        offer = table.get(token) if isinstance(token, str) else None
        scope = self.current()
        check(scope and offer and offer.expires > time.monotonic() and offer.epoch == scope[1]
              and offer.version == scope[2])
        row = offer.hint
        check(isinstance(data.get("templateId"), str))
        spec = self.templates().get(data["templateId"])
        check(spec and spec["driver"] == row["driver"] and data.get("host") == row["host"]
              and (not row["templates"] or data["templateId"] in row["templates"])
              and all(data.get(k) == row.get(k) for k in ("port", "serial"))
              and set(data) <= {"name", "templateId", *DRIVERS[row["driver"]].inputs,
                                "saveBedPhotos", "bedPhotoPolicy"})
        check(physical(row) not in self.known(), "这台设备已在工作室中。")
        return offer, sm.digest(spec)

    async def select(self, action, data):
        c, scope = self.c, self.current()
        check(action in ("test", "save") and data.pop("version", None) == self.version())
        token = data.pop("discoveryToken")
        offer, template = self.validate(self.choices, token, data)
        try:
            await c.barrier()
            check(scope == self.current())
            offer, _ = self.validate(self.choices, token, data)
            body = dict(action=action, data=data, token=offer.token, template=template, epoch=scope[1])
            if offer.who == c.me:
                result = await self.receive(c.me, "add-device", body)
            else:
                check(offer.who in self.peers())
                # No retries and no fallback after delivering a secret or intent.
                result = await c.call(offer.who, "add-device", body, timeout=40)
        except Conflict:
            raise HTTPException(409, UNAVAILABLE) from None
        check(result and self.current() and self.current()[:2] == scope[:2],
              UNCERTAIN if action == "save" else UNAVAILABLE)
        if result["status"] == 200 and action == "save":
            self.choices.pop(token, None)
            self.answers.pop(offer.who, None)
            return {"ok": True, "studio": True}
        return JSONResponse(result["body"], status_code=result["status"])

    async def receive(self, who, method, body):
        c, scope = self.c, self.current()
        check(scope and c.state.authorized(who) and body["epoch"] == scope[1])
        self.align(scope)
        if method == "find-devices":
            check(set(body) == {"epoch", "refresh"})
            return await self.survey(who, body["refresh"])
        check(method == "add-device" and set(body) == {"action", "data", "token", "template", "epoch"}
              and body["action"] in ("test", "save") and isinstance(body["data"], dict))
        token, data = body["token"], body["data"]
        offer, template = self.validate(self.issued, token, data)
        check(who == offer.who and template == body["template"])

        def valid():
            check(self.current() == scope and self.issued.get(token) is offer and c.state.authorized(who)
                  and (who == c.me or c.peer(who) and c.room.replica_target(c.peer(who)))
                  and time.monotonic() < offer.expires
                  and lan_discovery.on_link(offer.hint["host"], lan_discovery.local_interfaces(c.config))
                  and physical(offer.hint) not in self.known())

        async def confirm():
            # The physical read may take seconds. A new link, a new local
            # network or loss of permission while it ran invalidates the save.
            valid()
            await c.barrier()
            valid()

        try:
            if who != c.me:
                await c.barrier()
            valid()
            result = await self.change(body["action"], dict(data, version=offer.version),
                                       valid=valid, confirm=confirm, expected=physical(offer.hint))
            if isinstance(result, JSONResponse):
                return dict(status=result.status_code, body=json.loads(result.body))
            if body["action"] == "save":
                self.issued.pop(token, None)
                c.wake.set()
                result = dict(ok=True)
            return dict(status=200, body=result)
        except HTTPException as exc:
            return dict(status=exc.status_code, body=dict(detail=exc.detail))
        except Conflict:
            return dict(status=409, body=dict(detail=UNAVAILABLE))
