"""Short-lived one-use print plans owned by one MCP session on the collector."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
import unicodedata
from dataclasses import dataclass

from .api import Dashboard, JobError, Rejected, TransferRejected
from .uploads import Upload, render_photo


def _label(value):
    # Dashboard filenames and device names must not add instructions/lines to
    # the confirmation dialog. Only show the fields relevant to this operation.
    return "".join(
        c for c in str(value) if c.isprintable() and not unicodedata.category(c).startswith("C")
    )[:220]


@dataclass
class Plan:
    source: dict
    details: dict
    revision: int | None
    expires: float
    digest: str | None

    @property
    def photo(self):
        return "media" in self.details

    @property
    def queueable(self):
        return (
            self.revision is not None
            and not self.photo
            and "entry" not in self.source
            and self.details.get("canQueue") is True
        )

    @property
    def ready(self):
        return self.photo or (bool(self.details.get("token")) and not self.details.get("reasons"))

    def message(self, slots: list[int]) -> str:
        info = self.details
        title = f"立即打印至「{_label(info['printer'])}」({self.source['device']})"
        lines = [title, _label(info["filename"])]
        if self.digest:
            lines.append("SHA-256 " + self.digest[:16])
        if self.photo:
            if slots:
                raise JobError("照片任务无需选择耗材槽位")
            paper = "4 × 6 英寸" if info["media"] == "na_index-4x6_4x6in" else "3 × 3 英寸"
            lines.append(f"1 张 · {paper} · " + ("居中裁切" if info["fit"] == "cover" else "完整留白"))
            lines.append("请核对整张照片预览和当前相纸。确认后会向设备发送照片并消耗相纸和色带。")
        else:
            rows = info["filaments"]
            if not rows or len(slots) != len(rows) or any(type(s) is not int for s in slots):
                raise JobError("请按预检顺序逐项指定槽位 ID")
            lines.append(
                f"第 {info['plate']} 盘 · {_label(info['bed'])} · "
                + " / ".join(f"{n:g} mm" for n in info["nozzles"])
            )
            for row, slot in zip(rows, slots, strict=True):
                choice = next((c for c in row["choices"] if c["id"] == slot), None)
                if choice is None:
                    raise JobError("所选槽位与切片材质或喷嘴不符，请重新核对")
                requested = row.get("colorName") or row.get("color") or "颜色未知"
                current = choice.get("colorName") or choice.get("color") or "颜色未知"
                change = "（手动选择）" if slot != row.get("suggested") else ""
                profile = f" · {_label(choice['profile'])}" if choice.get("profile") else ""
                lines.append(
                    f"喷嘴 {row['tool'] + 1} · {_label(row.get('materialName') or row['type'])}"
                    f" · {_label(requested)} → {_label(choice['label'])} · {_label(current)}{profile}{change}"
                )
            lines.append(info.get("bedGuidance", "请现场确认打印板已清空并装好，核对板型、喷嘴和供料位置。")
                         + "确认后机器将开印。")
            if info.get("saveBedPhotos"):
                lines.append("已开启清床照片留存。确认后会拍照，加入工作室共享数据集，并备份到已配对的兼容主机，等待人工标注。")
        return "\n".join(lines)


class Jobs:
    def __init__(self, api: Dashboard, mode: str):
        self.api = api
        self.mode = mode
        self.plans: dict[str, Plan] = {}
        self.lock = asyncio.Lock()

    async def release(self, source):
        if source.get("upload"):
            try:
                await self.api.post("jobs/discard", upload=source["upload"])
            except JobError:
                # Temporary files are also reaped by Labtender after ten minutes.
                return False
        return True

    async def prepare(
        self, device, upload: Upload | None = None, record=None, entry=None, plate=None, fit="contain"
    ):
        if self.mode not in ("queue", "print"):
            raise JobError("只读模式不可提交任务")
        if sum(x is not None for x in (upload, record, entry)) != 1:
            raise JobError("请只提供上传编号、历史编号或队首编号中的一个")
        if plate is not None and not upload:
            raise JobError("历史和队首记录已绑定盘号")
        async with self.lock:
            for key, plan in list(self.plans.items()):
                if plan.expires <= time.monotonic():
                    expired = self.plans.pop(key, None)
                    if expired:
                        await self.release(expired.source)
            if len(self.plans) >= 8:
                raise JobError("请先用 discard_job 释放不用的预检")
            d = await self.api.device(device)
            if d.get("kind") not in ("3d", "photo"):
                raise JobError("此设备不支持新建打印任务")
            if (await self.api.get("access")).get("manage") is not True:
                raise JobError("当前连接仅可读，请在受信网络核对看板管理权限")
            if d["kind"] == "photo" and (not upload or plate is not None):
                raise JobError("照片任务只支持单张图片")
            if d["kind"] == "3d" and fit != "contain":
                raise JobError("fit 仅用于照片")
            queue = d.get("printQueue") or {}
            source = {"device": device}
            image = digest = None
            started = time.monotonic()
            try:
                if upload is not None:
                    if upload.device != device or upload.kind != d["kind"]:
                        raise JobError("上传的文件类型或目标设备与当前设备不符")
                    name, data, digest = upload.name, upload.content, upload.digest
                    if d["kind"] == "photo":
                        media = d.get("media")
                        image = await asyncio.to_thread(render_photo, data, media, fit)
                        reply = await self.api.upload(device, "photo.jpg", image, media)
                        source["upload"] = reply["upload"]
                        if reply.get("media") != media:
                            raise JobError("相纸已变更，请重新预检")
                        info = {
                            "printer": d["name"],
                            "filename": name,
                            "fit": fit,
                            "media": media,
                            "copies": 1,
                            "printSha256": hashlib.sha256(image).hexdigest(),
                        }
                    else:
                        reply = await self.api.upload(device, name, data)
                        source["upload"] = reply["upload"]
                        plates = reply["plates"]
                        if plate is None and len(plates) == 1:
                            plate = plates[0]
                        if plate not in plates:
                            raise JobError(f"请指定一个 plate，可选盘号为 {plates}")
                        source["plate"] = plate
                elif entry is not None:
                    items = queue.get("items", [])
                    if not items or items[0]["id"] != entry or items[0].get("review"):
                        raise JobError("只能核对未处于待确认状态的队首任务")
                    source.update(entry=entry, record=items[0]["record"])
                else:
                    source["record"] = record

                if d["kind"] == "3d":
                    info = await self.api.post("reprint/prepare", **source)
                    remote_digest = info.get("sha256")
                    if remote_digest and digest and remote_digest != digest:
                        raise JobError("服务器切片哈希与上传文件不一致")
                    digest = digest or remote_digest
                    embedded = info.pop("image", None)
                    if embedded:
                        image = base64.b64decode(
                            embedded.removeprefix("data:image/png;base64,"), validate=True
                        )
                    elif source.get("record") and info.get("cover"):
                        image, _ = await self.api.request(
                            "GET", f"/api/v1/print-history/{source['record']}/archive/cover", image=True
                        )
                    if info.get("plate") != source.get("plate", info.get("plate")):
                        raise JobError("返回的盘号不一致")
                plan = Plan(source, info, queue.get("revision"), started + 175, digest)
                if plan.expires <= time.monotonic():
                    raise JobError("预检超时，请重新核对")
                key = secrets.token_urlsafe(18)
                fields = (
                    "printer",
                    "model",
                    "bed",
                    "bedGuidance",
                    "saveBedPhotos",
                    "nozzles",
                    "filename",
                    "plate",
                    "cover",
                    "seconds",
                    "grams",
                    "storage",
                    "filaments",
                    "reasons",
                    "media",
                    "fit",
                    "copies",
                    "printSha256",
                )
                result = {k: info[k] for k in fields if k in info}
                result.update(
                    device=device,
                    plan_id=key,
                    sha256=digest,
                    canQueue=plan.queueable,
                    canStart=plan.ready and self.mode == "print",
                    expiresInSeconds=max(0, int(plan.expires - time.monotonic())),
                )
                self.plans[key] = plan
                return result, image
            except BaseException:
                await self.release(source)
                raise

    def lookup(self, key):
        plan = self.plans.get(key)
        if not plan or plan.expires <= time.monotonic():
            raise JobError("预检已过期、已使用或属于另一个客户端，请重新核对")
        return plan

    async def discard(self, key):
        plan = self.plans.pop(key, None)
        if not plan:
            raise JobError("预检不存在或已使用")
        return {"discarded": True, "temporaryFileReleased": await self.release(plan.source)}

    async def enqueue(self, key):
        plan = self.lookup(key)
        if self.mode not in ("queue", "print") or not plan.queueable:
            raise JobError("当前任务无法入队。仅支持新的 3D 切片或历史归档")
        # Consume before yielding, so concurrent clicks cannot create two entries.
        del self.plans[key]
        try:
            queue = await self.api.post("reprint/queue", revision=plan.revision, **plan.source)
            if not queue.get("items") or queue.get("revision") != plan.revision + 1:
                raise JobError("无法确认队列回执")
            return {
                "status": "queued",
                "device": plan.source["device"],
                "queue": queue,
                "entry": queue["items"][-1]["id"],
                "position": len(queue["items"]),
            }
        except JobError as exc:
            await self.release(plan.source)
            raise JobError(f"{exc}。请先用 get_job_status 检查队列，勿自动重试") from None

    async def change(self, action, device, revision, *, entry=None, entries=None, plan_id=None,
                     target_device=None, target_revision=None):
        if self.mode not in ("queue", "print"):
            raise JobError("当前连接不允许修改队列")
        data = dict(action=action, device=device, revision=revision)
        plan = None
        if action == "reordered":
            data.update(entries=entries)
        else:
            data.update(entry=entry)
        if action == "moved":
            if device == target_device:
                raise JobError("请选择另一台目标打印机")
            data.update(target=target_device, target_revision=target_revision)
        if action == "replaced":
            plan = self.lookup(plan_id)
            if (not plan.queueable or plan.source["device"] != device or plan.revision != revision
                    or not plan.digest or not plan.details.get("plate")):
                raise JobError("请用同一设备和最新队列版本重新预检替换切片")
            data.update(plan.source)
            data.update(digest=plan.digest, plate=plan.details["plate"])
            del self.plans[plan_id]
        try:
            reply = await self.api.post("reprint/queue/change", **data)
            queue = reply["queue"]
            if (reply["status"] != action or reply["device"] != device
                    or queue["revision"] != revision + 1):
                raise JobError("无法确认队列回执")
            ids = [row["id"] for row in queue["items"]]
            if (action == "reordered" and ids != entries) or (entry is not None and entry in ids):
                raise JobError("队列顺序或条目不符")
            if action in ("moved", "replaced"):
                if action == "moved":
                    queue = reply["targetQueue"]
                    if reply["targetDevice"] != target_device or queue["revision"] != target_revision + 1:
                        raise JobError("目标队列回执不符")
                if not 1 <= reply["position"] <= len(queue["items"]):
                    raise JobError("新条目位置不符")
                item = queue["items"][reply["position"] - 1]
                if (item["id"] != reply["newEntry"] or item["sha256"] != reply["sha256"]
                        or item["plate"] != reply["plate"]
                        or (plan and (plan.digest != item["sha256"] or plan.details["plate"] != item["plate"]))):
                    raise JobError("队列切片校验失败")
            return reply
        except (JobError, TypeError, ValueError, IndexError, KeyError) as exc:
            if plan:
                await self.release(plan.source)
            message = str(exc) if isinstance(exc, JobError) else "无法确认队列回执"
            raise JobError(f"{message}。请先用 get_job_status 核对相关队列，不要自动重试") from None

    async def start(self, key, slots, confirm):
        plan = self.lookup(key)
        if self.mode != "print" or not plan.ready:
            raise JobError("目前不可开印，请检查权限和预检结果")
        message = plan.message(slots)
        del self.plans[key]
        submitted = False
        try:
            if not await confirm(message, plan.photo):
                return {"status": "cancelled", "sent": False}
            if plan.expires <= time.monotonic():
                raise JobError("确认期间预检已过期，请重新核对")
            if not plan.photo:
                # No camera request on prepare, queue, cancellation or a missing form.
                bed = await self.api.post("reprint/bed", token=plan.details["token"])
                if not isinstance(bed.get("check"), str) or not bed["check"]:
                    raise JobError("未拿到本次打印板核对结果，没有发送")
                if plan.expires <= time.monotonic():
                    raise JobError("打印板核对期间预检已过期，请重新核对")
            submitted = True
            if plan.photo:
                response = await self.api.post("jobs/photo/start", **plan.source, confirmed=True)
            else:
                response = await self.api.post(
                    "reprint/start", token=plan.details["token"], slots=slots,
                    check=bed["check"], cleared=True, confirmed=True
                )
        except Rejected as exc:
            submitted = False
            result = {"status": "rejected", "device": plan.source["device"], "detail": str(exc)}
            if isinstance(exc, TransferRejected):
                result.update(sent=False, stage=exc.stage, reason=exc.reason)
            return result
        except JobError as exc:
            if not submitted:
                raise
            return {
                "status": "uncertain",
                "device": plan.source["device"],
                "detail": f"{exc}。请只读核对任务，勿重发",
            }
        finally:
            if not submitted:
                await self.release(plan.source)
        if not isinstance(response, dict):
            response = {}
        result = {k: response[k] for k in ("status", "job", "queue", "queueError", "sampleSaved", "sampleWarning") if k in response}
        if result.get("status") not in ("started", "accepted", "rejected"):
            result.update(status="uncertain", detail="未确认打印机回执，请只读核对任务，勿重发")
        return result | {
            "device": plan.source["device"],
            "filename": plan.details["filename"],
            "sha256": plan.digest,
        }
