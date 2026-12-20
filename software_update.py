"""Per-host update preferences, idle gate and one-shot worker leases.

The management service owns the decision to switch. Only the installed helper
may claim that decision, and the installer checks it again immediately before
stopping the service. Queues are durable, while open approvals are not.
"""
import asyncio
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

import mesh
import release_update as release

DAY = 86400
IDLE_SECONDS = 30
LEASE_SECONDS = 3600
API = "/manage/software"
FAILURE = "更新未完成，当前版本仍在运行。请检查网络、可用空间和安装日志后重试。"


def installed_platform(current):
    root = release.ROOT
    if os.name == "nt" and root.name == "app" and (root / "updater.py").is_file():
        return "windows"
    if (sys.platform == "darwin" and (root / "mac_node.py").is_file()
            and root.parent.name == "Resources" and root.parents[1].name == "Contents"
            and root.parents[2].suffix == ".app" and (root / "RELEASE.json").is_file()
            and os.access(root.parents[3], os.W_OK)):
        import platform
        try:
            manifest = json.loads((root / "RELEASE.json").read_bytes())
            if (manifest["version"] != current or manifest.get("localTest") is not False
                    or platform.machine() not in ("arm64", "x86_64")):
                return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return "macos-" + platform.machine()
    if (sys.platform == "linux" and root == Path.home() / ".local/share/labtender/releases" / current
            and (root / "RELEASE.json").is_file() and (root / "deploy/host.py").is_file()):
        return "linux"
    return None


def device_block(rows):
    for row in rows:
        kind = row.get("kind")
        state = row.get("state")
        if state in ("RUNNING", "PREPARE", "PAUSE", "PAUSED", "SLICING", "PRINTING", "PROCESSING"):
            return "设备正在工作或暂停中"
        if kind in ("3d", "photo"):
            if not row.get("online") or state not in ("IDLE", "FINISH", "FAILED", "CANCELLED", "STOPPED"):
                return "等待确认打印机空闲"
            if kind == "photo" and (row.get("queue") or row.get("photoJobs") or row.get("jobsError")):
                return "照片打印队列尚未空闲"
    return ""


def busy(state, mcp, healthy):
    if not healthy():
        return "等待设备状态刷新"
    if getattr(state, "replication", None) and state.replication.transferring:
        return "正在同步工作室副本"
    if getattr(state, "plugins", None) and state.plugins.pending:
        return "正在接收、切片、计算或等待取回模型"
    jobs = state.reprints
    if jobs.busy or jobs.lock.locked() or state.bed_sampler.tasks:
        return "正在发送任务或保存设备数据"
    now = time.monotonic()
    if any(ticket.expires > now for ticket in jobs.tickets.values()):
        return "有待确认的开印操作"
    if (any(expires > now for _, expires in jobs.uploads.items.values())
            or getattr(getattr(mcp, "uploads", None), "pending", None)):
        return "有文件正在上传或暂存"
    if jobs.history.error or jobs.history.pending:
        return "等待打印历史恢复"
    for printer in jobs.printers:
        job = getattr(printer, "job", None)
        for field in ("saving", "inflight"):
            task = getattr(job, field, None)
            if task and not task.done():
                return "正在读取或保存切片"
        snapshot = printer.snapshot()
        if snapshot.get("kind") == "3d" and jobs.history.reprint_pending(snapshot["id"]):
            return "正在等待开印回执"
        reason = device_block([snapshot])
        if reason:
            return reason
    return ""


def launch_linux():
    # A child of labtender.service would be killed along with the old dashboard.
    subprocess.run(["systemd-run", "--user", "--collect", "--unit=labtender-update",
                    "--property=NoNewPrivileges=yes", "--property=RuntimeMaxSec=3500",
                    sys.executable, "-I", "-B", str(release.ROOT / "release_update.py")],
                   check=True, timeout=15)


class Updates:
    def __init__(self, current, platform, home, save, activity, *, private=8081):
        self.current, self.platform = current, platform
        self.activity, self.private = activity, private
        self.path = home / "software-update.json"
        self.save = save
        self.data = dict(source="github", auto=False, checked=0, latest=None, scheduled=None, attempted=None, skipped=None, error="")
        self.checking = False
        self.transfers = 0
        self.idle_since = None
        self.until = self.settle_until = 0
        self.launched = -100.0
        self.lease = None
        self.hold = ""
        self.secret = ""
        if not platform:
            return
        try:
            if self.path.exists():
                state = json.loads(self.path.read_bytes())
                item = state.get("latest")
                if item is not None:
                    if release.version(item["version"]) <= release.version(current):
                        state.update(latest=None, scheduled=None, error="")
                    elif (not release.SHA.fullmatch(item["digest"]) or type(item["size"]) is not int
                          or not isinstance(item["notes"], str)):
                        raise ValueError()
                if (state.get("scheduled") not in (None, "auto", "manual")
                        or state.get("scheduled") and not state.get("latest")
                        or state.get("scheduled") == "auto" and not state["auto"]):
                    raise ValueError()
                if type(state["auto"]) is not bool or type(state["checked"]) not in (int, float):
                    raise ValueError()
                if state.get("source", "github") not in release.DOWNLOAD_SOURCES:
                    raise ValueError()
                self.data.update(state)
            if platform != "windows":
                save(home / release.KEY, secrets.token_hex(32))
            key = home / release.KEY if platform != "windows" else release.key_path()
            self.secret = json.loads(key.read_bytes())
            if not release.SHA.fullmatch(self.secret):
                raise ValueError()
        except (OSError, TypeError, KeyError, ValueError, AttributeError):
            # A damaged preference file must never turn on unattended installs.
            self.platform = None
            self.data.update(auto=False, scheduled=None, latest=None, error="无法读取更新配置，请检查本机安装。")

    def write(self, **fields):
        updated = self.data | fields
        self.save(self.path, updated)
        self.data = updated

    def block(self):
        if self.transfers or time.monotonic() < self.settle_until:
            return "正在传输文件或核对任务"
        try:
            return self.activity()
        except Exception:
            return "等待确认设备状态"

    @property
    def switching(self):
        return self.until > time.monotonic()

    def status(self):
        item = self.data["latest"]
        pending = self.data["scheduled"]
        if self.switching:
            phase = "switching"
        elif self.lease:
            phase = "preparing"
        elif pending:
            phase = "waiting"
        elif self.checking:
            phase = "checking"
        else:
            phase = "available" if item else "idle"
        return dict(current=self.current, supported=bool(self.platform), auto=self.data["auto"],
                    source=self.data["source"], linuxDependencies=self.platform == "linux",
                    checked=self.data["checked"], latest=item, phase=phase,
                    reason=self.hold if phase == "waiting" else "", error=self.data["error"],
                    failed=bool(item and item["version"] == self.data["attempted"] and not pending))

    async def check(self):
        if self.checking or self.data["scheduled"] or self.switching:
            raise HTTPException(409, "正在检查或准备更新")
        self.checking = True
        try:
            try:
                item = await asyncio.to_thread(release.latest, self.current, self.platform)
            except Exception:
                self.write(checked=time.time(), error="无法核验官方发行版，请稍后重试。")
                return
            automatic = (self.data["auto"] and item and item["version"] not in
                         (self.data["attempted"], self.data["skipped"]))
            self.write(checked=time.time(), latest=item, error="", scheduled="auto" if automatic else None)
            self.idle_since = None
        finally:
            self.checking = False

    async def change(self, body):
        operation = body.get("operation")
        if "operation" in body:
            if (not isinstance(operation, str) or not mesh.NODE.fullmatch(operation)
                    or set(body) != {"action","version","operation"} or body["action"] != "install"):
                raise HTTPException(400, "无效的更新操作编号")
            body = {k:v for k,v in body.items() if k != "operation"}
            for old in self.data.get("operations", []):
                if old["id"] == operation:
                    if old["version"] != body["version"]:
                        raise HTTPException(409, "操作编号已使用")
                    return self.status()

        if not self.platform:
            raise HTTPException(409, "请先通过正式安装包安装更新服务")
        if self.switching or self.checking:
            raise HTTPException(409, "更新状态已变化")
        item = self.data["latest"]
        if body == {"action": "check"}:
            await self.check()
        elif (set(body) == {"action", "source"} and body["action"] == "source"
              and isinstance(body["source"], str) and body["source"] in release.DOWNLOAD_SOURCES):
            if self.data["scheduled"] or self.lease:
                raise HTTPException(409, "请先取消已安排的更新，再切换下载源")
            self.write(source=body["source"])
        elif body == {"action": "cancel"} and self.data["scheduled"]:
            self.write(scheduled=None, skipped=item["version"], attempted=None)
            self.lease = None
        elif (set(body) == {"action", "auto"} and body["action"] == "configure"
              and type(body["auto"]) is bool):
            auto = body["auto"]
            pending = self.data["scheduled"]
            if not auto and pending == "auto":
                pending = None
            elif (auto and item and not pending and not self.data["error"]
                    and item["version"] != self.data["attempted"]):
                pending = "auto"
            self.write(auto=auto, scheduled=pending, skipped=None)
            if not pending:
                self.lease = None
        elif item and body == {"action": "install", "version": item["version"]}:
            if not self.data["scheduled"]:
                fields = {}
                if operation:
                    fields["operations"] = self.data.get("operations", [])[-31:] + [
                        {"id": operation, "version": item["version"]}]
                self.write(scheduled="manual", skipped=None, error="", **fields)
            elif operation:
                raise HTTPException(409, "已有更新任务，请先核对状态")
        else:
            raise HTTPException(409, "请刷新后核对可用版本")
        self.idle_since = None
        if self.data["scheduled"]:
            self.hold = self.block() or "正在确认设备持续空闲"
        return self.status()

    def fail(self):
        self.write(scheduled=None, attempted=self.data["latest"]["version"], error=FAILURE)
        self.lease = None
        self.idle_since = None

    def ready(self):
        if not self.data["scheduled"] or self.lease or self.switching:
            return False
        self.hold = self.block()
        if self.hold:
            self.idle_since = None
            return False
        now = time.monotonic()
        if self.idle_since is None:
            self.idle_since = now
        if now - self.idle_since < IDLE_SECONDS:
            self.hold = "正在确认设备持续空闲"
            return False
        self.hold = "等待本机更新服务"
        return True

    def worker(self, body):
        if body == {"action": "claim"}:
            if not self.ready():
                return {}
            self.lease = secrets.token_hex(32)
            self.launched = time.monotonic()
            item = self.data["latest"]
            return dict(target=item["version"], digest=item["digest"], lease=self.lease,
                        source=self.data["source"])
        if (self.platform == "windows" and body.get("action") == "switch"
                and body.get("lease") == "manual"):
            if self.switching or self.lease or self.block():
                return {"ready": False}
            self.until = time.monotonic() + 90
            return {"ready": True}
        if not self.lease or body.get("lease") != self.lease:
            return {}
        if body.get("action") == "failed":
            self.fail()
            return {}
        target = self.data["latest"]["version"]
        if body != {"action": "switch", "lease": self.lease, "target": target}:
            return {}
        self.hold = self.block()
        if self.hold or time.monotonic() - self.launched > LEASE_SECONDS:
            self.idle_since = self.lease = None
            return {"ready": False}
        # No await between checking live state and closing the admission gate.
        self.write(scheduled=None, attempted=target, error="")
        self.lease = None
        self.until = time.monotonic() + 90
        return {"ready": True}

    async def tick(self):
        if self.lease and time.monotonic() - self.launched > LEASE_SECONDS:
            self.fail()
        elif self.ready():
            if time.monotonic() - self.idle_since > 180:
                self.fail()
            elif self.platform == "linux" and time.monotonic() - self.launched > 90:
                self.launched = time.monotonic()
                try:
                    await asyncio.to_thread(launch_linux)
                except (OSError, subprocess.SubprocessError):
                    if self.data["scheduled"] and not self.lease:
                        self.fail()
        elif (not self.checking and not self.data["scheduled"] and not self.switching
              and not 0 <= time.time() - self.data["checked"] < DAY):
            await self.check()

    async def run(self):
        while self.platform:
            await asyncio.sleep(5)
            try:
                await self.tick()
            except (OSError, HTTPException):
                self.hold = "无法保存更新状态，稍后重试"

    async def dispatch(self, scope, receive, send, handler):
        if scope["type"] != "http" or not self.platform:
            return await handler(scope, receive, send)
        path = scope["path"]
        track = (scope["method"] != "GET" or path.endswith(("/download", "/paths", "/cover", "/top"))
                 or "/job/" in path or "/manage/replica/" in path)
        if not track or path in (API, release.WORKER):
            return await handler(scope, receive, send)
        if self.switching:
            return await JSONResponse({"detail": "看板正在更新，请稍后重试"}, 503)(scope, receive, send)
        self.transfers += 1
        self.idle_since = None
        try:
            return await handler(scope, receive, send)
        finally:
            self.transfers -= 1
            if path == "/manage/files/stage":
                self.settle_until = max(self.settle_until, time.monotonic() + 180)
            elif path.endswith(("/reprint/start", "/jobs/photo/start")):
                self.settle_until = max(self.settle_until, time.monotonic() + 120)
            elif path.endswith("/reprint/prepare") and path.startswith(("/manage/mesh/peer/", mesh.PREFIX + "/")):
                self.settle_until = max(self.settle_until, time.monotonic() + 180)

    def install(self, admin):
        @admin.get(API)
        async def state(req: Request):
            result = self.status()
            if mesh.TUNNEL in req.scope:
                result["operations"] = self.data.get("operations", [])
            return result

        @admin.post(API)
        async def change(req: Request):
            body = await mesh.settings_body(req, limit=512)
            if mesh.TUNNEL in req.scope and body.get("action") == "install" and "operation" not in body:
                raise HTTPException(400, "缺少更新操作编号")
            try:
                return await self.change(body)
            except OSError:
                raise HTTPException(503, "无法保存更新设置") from None

        @admin.post(release.WORKER)
        async def worker(req: Request):
            if (not self.platform or tuple(req.scope["server"]) != ("127.0.0.1", self.private)
                    or not hmac.compare_digest(req.headers.get("x-labtender-worker", "").encode(),
                                               self.secret.encode())):
                raise HTTPException(403)
            return self.worker(await mesh.settings_body(req, limit=512))
