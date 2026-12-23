"""Pure studio computations. No credential, command, transfer or activation jobs.

The input to training is a bounded vector packet, never a directory of photos.
Like the photos it is borrowed, so withdrawal also retires the packet. The
local analyzer's default permission is not permission to serve other hosts.
"""
import asyncio
import hashlib
import json

import bed_model
import filament_analysis as analysis
import studio_members as sm
from studio_plans import require

KINDS = {"slice": "slice", "bed-train": "train", "filament-analysis": "analysis"}
STALE = "标注或原件已变更，请重新核对"


def inputs_current(index, item, *, retained=False):
    """Use only journal facts here. Followers must agree during replay."""
    kind = item.get("kind")
    if kind == "analysis":
        sha = item["input"]["sha"]
        tree = index.directory
        return (sha in index.shared_files() and sha not in tree.retired
                and (retained or index.reusable(sha))
                and item["parameters"].get("sha256") == sha)
    if kind == "train":
        camera = item["parameters"]["camera"]
        if not item.get("samples") or camera not in index.devices:
            return False
        for uid, revision in item["samples"].items():
            entry = index.records.get(uid)
            if (not entry or entry["type"] != "sample" or entry["deleted"]
                    or not index.authorized(entry["source"]) or entry["revision"] != revision):
                return False
            sample = entry["value"]
            if (sample.get("physical") != camera or not sample["shared"] or sample["excluded"]
                    or sample["trashed"] or sample["label"] not in bed_model.LABELS):
                return False
    return True


def photos(center, camera):
    return sorted((r for r in center.catalog.records("sample")
                   if r["value"].get("physical") == camera and not r["value"]["excluded"]
                   and r["value"]["shared"] and not r["value"]["trashed"]
                   and r["value"]["label"] in bed_model.LABELS), key=lambda r: r["id"])


async def training(center, camera):
    """Keep the grouping of observations of the same run across host switches."""
    channel = center.channel
    records = photos(center, camera)
    bed_model.check(records, "还没有可用的工作室标注")
    bed_model.check(len(records) <= bed_model.MAX_ROWS, "照片过多，请先整理数据集")
    samples = {r["id"]: r["revision"] for r in records}
    rows, runs, aliases = [], [], {}
    for event in center.catalog.events():
        value = event["value"]
        if value["physical"] != camera:
            continue
        row = value["row"]
        runs.append((event["id"], row["first"], row["seen"], row.get("ended")))
        for owner, _, number in event["aliases"]:
            aliases.setdefault((owner, number), set()).add(event["id"])
    for entry in records:
        owner, value = entry["source"], entry["value"]
        task = dict(value["task"])
        if old := task.get("record"):
            candidates = aliases.get((owner, old), set())
            # Never use a naked local row number across installations.
            task["record"] = next(iter(candidates)) if len(candidates) == 1 else sm.digest([owner, old])
        if old := task.get("entry"):
            task["entry"] = sm.digest([owner, old])
        rows.append(dict(value, id=entry["id"], task=task))
    sources = {s["id"]: s["sha256"] for s in rows}
    for sha in set(sources.values()):
        if sha not in center.content.checked:
            await center.content.read(sha)
        require(channel is center.channel and center.clean(), STALE)
    vault = center.vault
    def image(key):
        return vault.read(sources[key])
    raw = await asyncio.to_thread(bed_model.features, rows, image, runs, camera)
    require(channel is center.channel and center.clean()
            and {r["id"]: r["revision"] for r in photos(center, camera)} == samples, STALE)
    return raw, samples


def verify(raw, options, inputs):
    meta = dict(sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
    if options["provider"] == bed_model.Trainer.id:
        bed_model.verify_result(inputs, raw, options["camera"])
        metrics = bed_model.validate(raw, options["camera"])["metrics"]
        return dict(meta, metrics=metrics, clearAllowed=bed_model.clear_allowed(metrics))
    analysis.Analyzer.validate(options)
    decoded = analysis.decode(raw, options)
    # A negative analysis from another host never becomes a zero-use report.
    # Only its local owner can check the original and conclude there is no data.
    require(decoded != "null", "没有可复用的耗材统计")
    detail = json.loads(decoded)
    detail.pop("extrusion", None)  # kept with the verified result, outside the log
    return dict(meta, detail=detail, plate=int(options["plate"]))


def analysis_id(group, options):
    return sm.digest([group, analysis.Analyzer.version, options])[:32]


async def analyze(center, coordinator, plate):
    """Join a single certified job if the original is already studio-owned.

    An archive not yet indexed, a local-only analysis preference, or a
    negative remote result all keep the existing local verification path.
    """
    opts = plate.options()
    if not coordinator.plugins.allow_analysis("lan") or plate.key in coordinator.local_retry:
        return False
    if not (entry := center.catalog.files().get(plate.sha)):
        return False
    if entry["scope"] != "studio" or not inputs_current(center.state, dict(
            kind="analysis", parameters=opts, input={"sha": plate.sha})):
        return False
    uid = analysis_id(center.log.group, opts)
    row = center.work.get(uid)
    if not row:
        if uid in center.state.compute:
            return False
        if not await asyncio.to_thread(coordinator.ledger.valid, plate):
            return True
        # This is an already-owned object. Loading through the legacy worker
        # claim would unnecessarily defer even a completed result for 21 min.
        raw = await center.content.read(plate.sha)
        require(len(raw) == plate.size, STALE)
        if not (raw and center.clean() and coordinator.plugins.allow_analysis("lan")
                and await asyncio.to_thread(coordinator.ledger.valid, plate)):
            return True
        await center.work.create(uid, opts, raw, name="耗材分析")
        coordinator.message = "正在核对耗材用量"
        return True
    if row["parameters"] != opts or row["kind"] != "analysis":
        return False
    if row["status"] in ("failed", "cancelled"):
        coordinator.local_retry.add(plate.key)
        return False
    if row["status"] == "done":
        data = analysis.decode(await center.content.read(row["result"]["sha"]), opts)
        if (data == "null" or center.work.get(uid) is not row
                or not coordinator.plugins.allow_analysis("lan")):
            coordinator.local_retry.add(plate.key)
            return False
        if await asyncio.to_thread(coordinator.ledger.store, plate, data, reused=True):
            coordinator.pending -= 1
            coordinator.reused += 1
            coordinator.message = ""
    else:
        coordinator.message = "正在核对耗材用量"
    return True
