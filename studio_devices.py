"""Authorized connection profiles and independent, pinned local monitoring."""
import asyncio
import contextlib
import hashlib
import ipaddress
import re
import secrets
import subprocess
import time

from fastapi import HTTPException, Request

from device_adapters import DRIVERS, adapter
from device_support import configured
from device_templates import catalog, normalize
from discovery import Announcements, ipp_hosts, usable
import mesh
from photo import printer_uuid
from print_history import ACTIVE, identifier
from shared_devices import fingerprint
import studio_members as sm
import studio_outcomes
from studio_plans import Conflict, SHA, require

PROFILE_FIELDS = {"name", "model", "host", "templateId"}
BAMBU_FIELDS = {"serial", "code", "certificate_sha256"}
STALE = "无法确认设备当前状态，请检查实机后再试"
ROTATE = "请先在打印机更换访问码，再到工作室设置中核验新码"


def valid_profile(body, descriptor):
    """No host tokens, local opt-ins, sessions, ports supplied by discovery or arbitrary URLs."""
    sm.require(set(body) == {"salt", "physical", "revision", "row", "template"}
               and SHA.fullmatch(body["salt"]) and sm.digest(body) == descriptor["profile"]
               and body["revision"] == descriptor["revision"]
               and body["physical"] == descriptor["physical"])
    row, spec = body["row"], body["template"]
    driver = spec["driver"]
    sm.require(driver in ("bambu", "ipp") and normalize(spec) == spec
               and driver == descriptor["driver"] and spec["model"] == descriptor["model"] == row["model"]
               and descriptor["credential"] == (driver == "bambu")
               and fingerprint(row) == body["physical"] and row["name"] == descriptor["name"]
               and 0 < len(row["name"]) <= 64 and row["name"].isprintable()
               and 0 < len(row["templateId"]) <= 192 and row["templateId"].isprintable()
               and set(row) == PROFILE_FIELDS | (BAMBU_FIELDS if driver == "bambu" else {"ipp_uuid"}))
    sm.require(str(ipaddress.IPv4Address(row["host"])) == row["host"])
    if driver == "bambu":
        sm.require(re.fullmatch("[A-Za-z0-9]{8,32}", row["serial"])
                   and SHA.fullmatch(row["certificate_sha256"]) and re.fullmatch("[!-~]{8}", row["code"]))
    else:
        sm.require(printer_uuid(row["ipp_uuid"]) == row["ipp_uuid"])
    return body


def leaf(device):
    client = device.client
    if client.verified and getattr(client, "chain", None):
        return hashlib.sha256(client.chain[0]).hexdigest()


def fresh_report(device, row, now):
    """Check identity and report times while holding the printer lock."""
    return (device.connected and device.client.serial == row["serial"] and
            leaf(device) == row["certificate_sha256"] and device.code == row["code"]
            and "gcode_state" in device.data and 0 <= now - device.updated < 45
            and 0 <= now - device.state_updated < 45)


def fresh(device, row):
    """Even a working TCP connection and an old cached MQTT report do not suffice."""
    if row.get("serial"):
        with device.lock:
            return fresh_report(device, row, time.time())
    return (device.ipp_uuid == row["ipp_uuid"] and device.snapshot()["online"] is True)


class Devices:
    methods = {"profile", "protected", "stage-profile", "rotation-path", "rotate-profile"}

    def __init__(self, center, recovery):
        self.center, self.recovery = center, recovery
        self.dynamic, self.credentials, self.errors = {}, {}, {}
        self.probing = set()
        self.replaced = {}
        self.limit = asyncio.Semaphore(4)
        self.announcements = Announcements()
        self.last, self.saved_at, self.sticky, self.next_probe = {}, {}, {}, {}
        self.discovered, self.next_ipp = {}, 0
        self.known = {}
        self.local = {}

    def quorum_restored(self):
        for key, problem in list(self.errors.items()):
            if problem in ("quorum", "missing"):
                self.next_probe.pop(key, None)

    def configured(self):
        return {key: row for row in configured(self.center.config) if (key := fingerprint(row))}

    def identities(self):
        return {p.info["id"]: key for key, p in self.dynamic.items()}

    def observed_runs(self):
        """Capture current, authenticated jobs before taking the history lock."""
        result = {}
        for p in tuple(self.center.printers):
            name = p.info["id"]
            key = self.local_key(name)
            body = self.profile(key) if key else None
            if not body or body["template"]["driver"] != "bambu":
                continue
            if key in self.dynamic and (p is not self.dynamic[key] or not self.allowed(str(p.host))):
                continue
            with p.lock:
                if not fresh_report(p, body["row"], time.time()) or p.data["gcode_state"] not in ACTIVE:
                    continue
                task = p.data.get("subtask_name") or p.data.get("gcode_file")
                if task and isinstance(task, str):
                    result[name] = dict(task=task, identity=identifier(p.data), state=p.data["gcode_state"],
                                        seen=min(p.updated, p.state_updated), layer=p.data.get("layer_num"),
                                        layers=p.data.get("total_layer_num"))
        return result

    def local_key(self, device):
        return self.identities().get(device) or next((k for k, row in self.configured().items()
                                                     if row["id"] == device), None)

    def detach(self, key):
        p = self.dynamic.pop(key, None)
        if p:
            prior = self.replaced.pop(key, None)
            if p in self.center.printers:
                if prior:
                    self.center.printers[self.center.printers.index(p)] = prior
                    with contextlib.suppress(OSError, RuntimeError):
                        prior.start()
                else:
                    self.center.printers.remove(p)
            # Dropping the object from the active list invalidates live tickets.
            with contextlib.suppress(OSError, RuntimeError):
                p.stop()

    def stop(self):
        for key in list(self.dynamic):
            self.detach(key)
        self.credentials.clear()
        self.known.clear()
        self.last.clear()
        self.saved_at.clear()
        self.sticky.clear()
        self.errors.clear()
        self.next_probe.clear()
        self.announcements.close()

    def changed(self):
        self.known.clear()
        if not self.center.clean():
            for key in list(self.dynamic):
                self.detach(key)

    def committed(self, cmd):
        if cmd["kind"] in ("admit", "council", "revoke", "retire"):
            self.changed()
            for key, desc in self.center.state.devices.items():
                if desc["rotate"]:
                    self.detach(key)
        if cmd["kind"] == "profile":
            key = cmd["data"]["physical"]
            self.detach(key)
            self.credentials.pop(key, None)
            self.next_probe.pop(key, None)
            self.known.pop(key, None)
            desc = self.center.state.devices[key]
            if self.center.clean() and (sealed := self.center.vault.get("staged-profiles", desc["profile"])):
                self.save(key, desc, sealed)

    def profile(self, key, *, quarantined=False):
        c = self.center
        if not c.ready() or key not in c.state.devices:
            return
        descriptor = c.state.devices[key]
        if descriptor["rotate"] and not quarantined:
            return
        body = self.credentials.get(key)
        if not body or sm.digest(body) != descriptor["profile"]:
            body = c.vault.get("profile", key)
            if not body or sm.digest(body) != descriptor["profile"]:
                return
            self.credentials[key] = valid_profile(body, descriptor)
        return body

    def source(self, row, device, template):
        driver = template["driver"]
        allowed = PROFILE_FIELDS | (BAMBU_FIELDS if driver == "bambu" else {"ipp_uuid"})
        clean = {k: row[k] for k in allowed if k in row}
        if driver == "bambu":
            pin = leaf(device)
            if not pin or row.get("certificate_sha256") and row["certificate_sha256"] != pin:
                return
            clean["certificate_sha256"] = pin
        elif driver != "ipp" or not row.get("ipp_uuid"):
            return
        if fresh(device, clean):
            return clean

    async def publish(self, row, device, template, *, rotation=False, expected_revision=None):
        c, key = self.center, fingerprint(row)
        prior = c.state.devices.get(key)
        explicit = expected_revision is not None
        if explicit:
            require(prior and not rotation and not prior["rotate"] and type(expected_revision) is int
                    and expected_revision == prior["revision"] and row.get("enabled", True)
                    and self.configured().get(key, {}).get("id") == row["id"], STALE)
        if not key or not (clean := self.source(row, device, template)):
            return
        old = self.profile(key, quarantined=True)
        if prior:
            if not old or (not explicit and not rotation and prior["source"] != c.me):
                return
            if explicit:
                require(clean.get("code") == old["row"].get("code")
                        and clean["model"] == old["row"]["model"]
                        and str(device.host) == clean["host"], STALE)
            if old["row"] == clean and old["template"] == template:
                return prior if explicit else None
            require(old["row"].get("certificate_sha256") == clean.get("certificate_sha256"), STALE)
            require(not prior["rotate"] or (rotation and old["row"]["code"] != clean["code"]), ROTATE)
        revision = prior["revision"] + 1 if prior else 1
        body = dict(salt=secrets.token_hex(32), physical=key, revision=revision, row=clean, template=template)
        descriptor = dict(physical=key, revision=revision, name=clean["name"], driver=template["driver"],
            model=clean["model"], credential="code" in clean, kind="3d" if "code" in clean else "photo",
            source=c.me, device=row["id"], profile=sm.digest(body))
        valid_profile(body, descriptor)
        # A profile decision never exposes a code in the log. Stage an
        # independently unlockable copy first so even a crash immediately
        # after committing the descriptor cannot strand the only password.
        state = await c.barrier()
        channel = c.channel
        require(state.devices.get(key) == prior)
        self.stage(descriptor, body)
        peers = state.active(c.log) - {c.me}
        if peers:
            async def stage(peer):
                payload = dict(physical=key, epoch=state.epoch, descriptor=descriptor, content=body)
                if explicit:
                    payload["replaces"] = prior["profile"]
                ack = await c.call(peer, "stage-profile", payload, timeout=10)
                return bool(ack and ack.get("profile") == descriptor["profile"])
            copies = [asyncio.create_task(stage(k)) for k in peers]
            try:
                for future in asyncio.as_completed(copies):
                    if await future:
                        break
                else:
                    raise Conflict("等待其他成员保存设备档案")
            finally:
                for f in copies:
                    if not f.done():
                        f.cancel()
                await asyncio.gather(*copies, return_exceptions=True)
        require(c.channel is channel and c.state.head == state.head and c.clean() and self.source(row, device, template) == clean)
        await c.submit("profile", descriptor)
        if c.state.devices[key]["profile"] == descriptor["profile"]:
            self.save(key, c.state.devices[key], body)
        return descriptor

    def stage(self, desc, body):
        vault = self.center.vault
        with vault.atomic():
            vault.put("staged-profiles", desc["profile"], body)
            vault.put("profile-age", desc["profile"], dict(at=time.time(), epoch=self.center.state.epoch))

    def save(self, key, desc, body):
        c = self.center
        require(c.clean() and c.state.devices[key] == desc and not desc["rotate"])
        valid_profile(body, desc)
        with c.vault.atomic():
            c.vault.put("profile", key, body)
            c.vault.drop("staged-profiles", desc["profile"])
            c.vault.drop("profile-age", desc["profile"])
        self.credentials[key] = body

    async def receive(self, who, method, body):
        c = self.center
        key = body["physical"]
        if method in ("rotation-path", "rotate-profile"):
            request = dict(body)
            code = request.pop("code") if method == "rotate-profile" else None
            route = await self.rotation_path(request)
            if method == "rotation-path":
                return dict(rank=route[1] if route else 0)
            require(route and c.state.authorized(who), STALE)
            return await self.verify_rotation(request, code, route[0])
        if method == "stage-profile":
            desc = body["descriptor"]
            before = c.state.devices.get(key, {})
            successor = before and not before["rotate"] and before["source"] != who
            require(desc["source"] == who and desc["physical"] == key and body["epoch"] == c.state.epoch
                    and desc["revision"] == before.get("revision", 0) + 1 and c.state.authorized(who)
                    and (not successor or body.get("replaces") == before["profile"]))
            content = valid_profile(body["content"], desc)
            prior = self.profile(key, quarantined=True) if before else None
            if successor:
                require(prior and prior["row"].get("code") == content["row"].get("code")
                        and prior["row"]["model"] == content["row"]["model"])
            if prior:
                require(prior["row"].get("certificate_sha256") == content["row"].get("certificate_sha256"))
                if before["rotate"]:
                    require(prior["row"]["code"] != content["row"]["code"])
            self.stage(desc, content)
            return dict(profile=desc["profile"])
        desc = c.state.devices[key]
        require(body == dict(physical=key, profile=desc["profile"], revision=desc["revision"],
                             epoch=c.state.epoch) and not desc["rotate"])
        if method == "protected":
            return dict(held=bool(self.profile(key)))
        state = await c.barrier()
        require(state is c.state and state.authorized(who) and c.state.devices[key] == desc)
        return dict(**body, content=self.profile(key))

    async def fetch(self, key, desc):
        c = self.center
        if desc["rotate"]:
            return
        if local := c.vault.get("staged-profiles", desc["profile"]):
            self.save(key, desc, local)
            return
        stamp = dict(physical=key, profile=desc["profile"], revision=desc["revision"], epoch=c.state.epoch)
        peers = c.state.active(c.log) - {c.me}
        for who in sorted(peers, key=lambda k: k != desc["source"]):
            result = await c.call(who, "profile", stamp, timeout=10)
            if result and (content := result.pop("content", None)) and result == stamp:
                require(c.clean() and stamp["epoch"] == c.state.epoch and c.state.authorized(who))
                self.save(key, desc, content)
                return


    def allowed(self, ip):
        cfg, recovery = self.center.config, self.recovery
        if cfg.get("local_only"):
            from windows_host import select_lan
            try:
                _, lan = select_lan(ip)
                return lan
            except HTTPException:
                return
        if recovery.address() and usable(ip, recovery.lan, recovery.local()):
            return str(recovery.lan)

    async def discover(self, bodies):
        recovery = self.recovery
        rows = [body["row"] for body in bodies.values()]
        serials = {r["serial"] for r in rows if "serial" in r}
        hits = self.announcements.read(recovery.address(), serials, recovery.lan, recovery.local()) if serials else {}
        uuids = {r["ipp_uuid"] for r in rows if "ipp_uuid" in r}
        if uuids and time.monotonic() >= self.next_ipp:
            self.next_ipp = time.monotonic() + 30
            self.discovered = {}
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self.discovered = await asyncio.to_thread(ipp_hosts, uuids)
        return hits | self.discovered

    def replacement(self, key, body):
        """Use a verified rotation without rewriting the private configuration.

        Only replace an enabled binding with the same pin, serial and model.
        Explicitly disabled, edited or ambiguous connections stay untouched.
        """
        c, row = self.center, body["row"]
        local = self.configured().get(key)
        if (not local or not local.get("enabled", True) or not row.get("serial")
                or not c.state.devices[key].get("rotated") or local.get("code") == row.get("code")
                or local.get("serial") != row["serial"] or local.get("model") != row["model"]
                or local.get("certificate_sha256") not in (None, row["certificate_sha256"])):
            return
        matches = [p for p in c.printers if p.info["id"] == local["id"]]
        if len(matches) == 1:
            old = self.replaced.get(key, matches[0])
            if (getattr(old.client, "serial", None) == row["serial"]
                    and old.code == local.get("code") and leaf(old) in (None, row["certificate_sha256"])):
                return old

    async def probe(self, key, body, host, *, test_only=False):
        if host in self.probing:
            return
        self.probing.add(host)
        try:
            return await self.inspect(key, body, host, test_only)
        finally:
            self.probing.discard(host)

    async def inspect(self, key, body, host, test_only):
        c, row = self.center, body["row"]
        lan, channel = self.allowed(host), c.channel
        if not lan:
            return
        require(c.clean() and c.state.devices[key]["physical"] == fingerprint(row), STALE)
        desc = c.state.devices[key]
        if test_only:
            require(desc["rotate"] and desc["revision"] == body["revision"], STALE)
        else:
            require(self.profile(key) == body, STALE)
        await c.barrier()
        require(c.channel is channel and self.allowed(host) == lan and c.clean()
                and c.state.devices.get(key) == desc, STALE)
        template = body["template"]
        driver = DRIVERS[template["driver"]]
        prior = None if test_only else self.replacement(key, body)
        did = prior.info["id"] if prior else "studio_" + key[:32]
        settings = dict(row, host=host, id=did, enabled=True)
        candidate = adapter(settings, template, c.home, lan)
        keep = False
        try:
            candidate.start()
            checks = await driver.inspect(candidate, False)
            if not checks.get("identity") or not checks.get(driver.required) or not fresh(candidate, row):
                return
            if test_only:
                require(c.channel is channel and self.allowed(host) == lan and c.clean()
                        and c.state.devices.get(key) == desc)
                return await self.publish(settings, candidate, template, rotation=True)
            async with c.lock:
                require(c.channel is channel and self.allowed(host) == lan and c.clean()
                        and self.profile(key) == body and key not in self.dynamic
                        and (key not in self.configured() if not prior else
                             self.replacement(key, body) is prior and prior in c.printers)
                        and fresh(candidate, row) and not any(p is not prior and
                            (p.info["id"] == did or str(getattr(p, "host", "")) == host)
                            for p in c.printers), STALE)
                candidate.studio_guarded = True
                self.dynamic[key] = candidate
                if prior:
                    candidate.studio_overlay = True
                    self.replaced[key] = prior
                    c.printers[c.printers.index(prior)] = candidate
                else:
                    c.printers.append(candidate)
                keep = True
            if prior:
                await asyncio.to_thread(prior.stop)
            return True
        finally:
            if not keep:
                await asyncio.to_thread(candidate.stop)

    async def backup(self, key, body, hits):
        c, row = self.center, body["row"]
        if other := self.dynamic.get(key):
            if other in c.printers and self.allowed(str(other.host)) and fresh(other, row):
                self.errors.pop(key, None)
                return
            self.detach(key)
        if self.next_probe.get(key, 0) > time.monotonic():
            return
        self.next_probe[key] = time.monotonic() + 20
        options = {ip for ip in hits.get(row.get("serial") or row.get("ipp_uuid"), set()) if self.allowed(ip)}
        if len(options) > 1:
            self.errors[key] = "identity"
            return
        # Allow stored hints only on a locally approved private interface.
        host = next(iter(options), row["host"])
        prior = self.replacement(key, body)
        if not self.allowed(host) or any(str(p.host) == host for p in c.printers
                                         if p is not prior and hasattr(p, "host")):
            self.errors[key] = "network"
            return
        if await self.probe(key, body, host):
            self.errors.pop(key, None)
        else:
            self.errors[key] = "verification"

    async def tick(self):
        c, channel = self.center, self.center.channel
        live = {d["profile"] for d in c.state.devices.values()}
        for sha, row in list(c.vault.items("profile-age")):
            if sha not in live and (row["epoch"] != c.state.epoch or row["at"] < time.time() - 3600):
                c.vault.drop("staged-profiles", sha)
                c.vault.drop("profile-age", sha)
        templates = catalog(c.config)
        configured_rows = self.configured()
        local = {p.info["id"]: p for p in c.printers}
        for key, row in configured_rows.items():
            if key in self.dynamic:
                body = self.profile(key)
                if body and self.replacement(key, body) and self.dynamic[key] in c.printers:
                    continue
                self.detach(key)
            p, spec = local.get(row["id"]), templates.get(row.get("templateId"))
            if row.get("enabled", True) and spec and p:
                if desc := c.state.devices.get(key):
                    if (desc["rotate"] or desc["source"] != c.me
                            or ((profile := self.profile(key)) and self.replacement(key, profile))):
                        continue
                with contextlib.suppress(Conflict, OSError, ValueError, KeyError):
                    await self.publish(row, p, spec)
                if c.channel is not channel:
                    return
        async def monitor(key, desc):
            try:
                async with self.limit:
                    if c.channel is not channel or c.state.devices.get(key) != desc:
                        return
                    if desc["rotate"]:
                        self.errors[key] = "rotate"
                        return
                    if not self.profile(key):
                        await self.fetch(key, desc)
                        if c.channel is not channel or c.state.devices.get(key) != desc:
                            return
                    if not (body := self.profile(key)):
                        self.errors[key] = "missing"
                        return
                    if key in self.configured() and not self.replacement(key, body):
                        self.errors.pop(key, None)
                        return
                    hits = await discovery[desc["driver"]]
                    if c.channel is channel and self.profile(key) == body:
                        await self.backup(key, body, hits)
            except Conflict:
                if c.channel is channel:
                    self.errors[key] = "quorum"
                    self.next_probe.pop(key, None)
            except (OSError, KeyError, ValueError, RuntimeError):
                if c.channel is channel:
                    self.errors[key] = "verification"

        # Discovery reads a shared socket once for all serials. Do not wait
        # for a slow IPP lookup before starting already-known MQTT probes.
        targets = {}
        for key, desc in c.state.devices.items():
            if body := self.profile(key):
                targets.setdefault(desc["driver"], {})[key] = body
            else:
                targets.setdefault(desc["driver"], {})
        discovery = {driver: asyncio.create_task(self.discover(rows)) for driver, rows in targets.items()}
        try:
            await asyncio.gather(*(monitor(k, d) for k, d in c.state.devices.items()))
        finally:
            for job in discovery.values():
                if not job.done():
                    job.cancel()
            await asyncio.gather(*discovery.values(), return_exceptions=True)

    def observations(self, rows):
        """Revalidate the monitored connection before advertising cached telemetry."""
        c = self.center
        if not c.ready():
            return rows
        observed = []
        paths = {p.info["id"]: p for p in c.printers}
        keys = {r["id"]: k for k, r in self.configured().items()} | self.identities()
        for row in rows:
            key = keys.get(row["id"])
            desc = c.state.devices.get(key)
            if not desc:
                observed.append(row)
                continue
            device, profile = paths.get(row["id"]), self.profile(key)
            if (profile and device and fresh(device, profile["row"]) and
                    (key not in self.dynamic or (self.dynamic[key] is device and self.allowed(str(device.host))))):
                if row.get("online") and row.get("state") == "FAILED" and profile["row"].get("serial"):
                    last = c.catalog.last_cancellation(key)
                    with device.lock:
                        # The row and the adapter must still belong to one
                        # uninterrupted run of identical outcome evidence.
                        now, sampled = time.time(), row.get("updated")
                        since = getattr(device, "studio_observed", {}).get("outcome", device.updated)
                        after = getattr(device, "studio_outcome_after", 0)
                        if (last and type(sampled) in (float, int) and since <= sampled <= device.updated
                                and now - sampled < 45 and last["row"]["ended"] > after
                                and fresh_report(device, profile["row"], now)):
                            row = studio_outcomes.display(row, device.data, last)
                observed.append(dict(row, studioRevision=desc["revision"]))
            else:
                observed.append(dict(row, online=False, canReprint=False, connection="stale", jobId=None,
                    lastState=row.get("lastState") or row.get("state"), state="OFFLINE", errors=[]))
        return observed

    def verify(self, device):
        c = self.center
        key = self.local_key(device.info["id"])
        require(c.clean() and key in c.state.devices and device in c.printers, STALE)
        require(not c.state.devices[key]["rotate"], ROTATE)
        body = self.profile(key)
        require(body and body["template"]["driver"] == "bambu" and fresh(device, body["row"]), STALE)
        if key in self.dynamic:
            require(device is self.dynamic[key] and self.allowed(str(device.host)), STALE)
        return key

    def diagnostics(self):
        c = self.center
        return dict(profiles=[dict(physical=key, name=d["name"], revision=d["revision"],
                     unlocked=bool(self.profile(key)), rotation=d["rotate"], local=key in self.dynamic,
                     status=self.errors.get(key, "verified")) for key, d in c.state.devices.items()])

    def rotation_source(self, request):
        c, key = self.center, request["physical"]
        old = self.profile(key, quarantined=True)
        require(c.clean() and old and c.state.devices[key]["rotate"] and
                request == dict(physical=key, revision=old["revision"], epoch=c.state.epoch,
                                profile=c.state.devices[key]["profile"]), ROTATE)
        return old

    async def rotation_path(self, request):
        """Choose a verifier without distributing a replacement code to probes."""
        key = request["physical"]
        old = self.rotation_source(request)
        hits = await self.discover({key: old})
        row = self.rotation_source(request)["row"]
        options = {ip for ip in hits.get(row["serial"], set()) if self.allowed(ip)}
        require(len(options) <= 1, STALE)
        if options:
            return next(iter(options)), 2
        if self.allowed(row["host"]):
            return row["host"], 1

    async def verify_rotation(self, request, code, host):
        old = self.rotation_source(request)
        require(isinstance(code, str) and re.fullmatch("[!-~]{8}", code) and code != old["row"]["code"], ROTATE)
        new = dict(old, row=dict(old["row"], code=code))
        desc = await self.probe(request["physical"], new, host, test_only=True)
        require(desc, STALE)
        return dict(profile=desc["profile"], revision=desc["revision"])

    async def rotate(self, data):
        c, key = self.center, data["physical"]
        channel = c.channel
        require(c.clean(), STALE)
        require(set(data) == {"physical", "revision", "code"} and type(data["revision"]) is int, ROTATE)
        request = dict(physical=key, revision=data["revision"], epoch=c.state.epoch,
                       profile=c.state.devices[key]["profile"])
        old, code = self.rotation_source(request), data["code"]
        require(isinstance(code, str) and re.fullmatch("[!-~]{8}", code) and code != old["row"]["code"], ROTATE)
        await c.barrier()
        local = await self.rotation_path(request)
        if local and local[1] == 2:
            await self.verify_rotation(request, code, local[0])
            return
        async def locate(who):
            reply = await c.call(who, "rotation-path", request, timeout=7)
            if isinstance(reply, dict) and reply.get("rank") in (1, 2):
                return reply["rank"], who
        paths = await asyncio.gather(*(locate(w) for w in c.state.active(c.log) - {c.me}))
        rank, who = max((p for p in paths if p), default=(0, None))
        if local and rank <= local[1]:
            require(c.channel is channel, STALE)
            await self.verify_rotation(request, code, local[0])
            return
        require(who and c.channel is channel and c.state.authorized(who), STALE)
        await c.barrier()
        self.rotation_source(request)
        require(c.channel is channel and c.state.authorized(who), STALE)
        # Exactly one authenticated verifier. A lost reply is not a
        # reason to repeat an update on another peer.
        result = await c.call(who, "rotate-profile", dict(request, code=code), timeout=45)
        require(c.channel is channel and c.clean() and isinstance(result, dict), STALE)
        desc = c.state.devices[key]
        require(not desc["rotate"] and desc["source"] == who and desc["revision"] == data["revision"] + 1
                and result == dict(profile=desc["profile"], revision=desc["revision"]), STALE)

    def install(self, admin):
        @admin.post("/manage/studio/rotate")
        async def rotate(req: Request):
            c = self.center
            c.local(req)
            data = await mesh.settings_body(req, limit=512)
            try:
                await self.rotate(data)
                return dict(ok=True)
            except (OSError, ValueError, TypeError, KeyError):
                raise HTTPException(409, "暂时无法确认更新结果。请刷新设备档案，核对设备和新码。") from None
