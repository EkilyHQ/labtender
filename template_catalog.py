"""Data-only template sources and per-definition pins for configured devices."""

import asyncio
import json
import re
import time
from time import monotonic
import uuid
from pathlib import Path

import httpx

from device_support import archived_bindings, configured, retired_template, versioned_id
from device_templates import BUILTINS, CUSTOM_ID, TemplateError, identity, normalize, text
from template_sources import MAX_BYTES, document, download, studio_url, unique_keys

# The remaining built-in IDs are immutable. Offline and network upgrades share
# plan(), which snapshots every changed definition still in use.
BASE_REVISION = 1
REGISTRY = Path(__file__).parent / "templates" / "registry" / "current.json"
SLUG = re.compile(r"(?!custom-)[a-z][a-z0-9-]{2,63}")
STUDIO = re.compile(r"studio-[0-9a-f]{32}")
MAX_SOURCES = 8
OFFICIAL = "official"


def check_archived_template(spec):
    """Validate inert pre-removal data in a backup. Never register an adapter."""
    if not retired_template(spec):
        normalize(spec)
        return
    if spec.get("schemaVersion") == 1 and spec.get("profile") == "makera-cnc":
        allowed = {"schemaVersion", "name", "profile", "panels"}
    elif spec.get("schemaVersion") == 2 and spec.get("driver") == "udp-status":
        allowed = {"schemaVersion", "name", "driver", "model", "discovery", "options", "panels"}
        text(spec.get("model"), "设备型号", 48)
        options = spec.get("options")
        columns = {"nameColumn", "addressColumn", "portColumn", "statusColumn"}
        if (not isinstance(options, dict) or set(options) != columns | {"columns", "timeout"}
                or not all(type(v) is int for v in options.values())
                or not 4 <= options["columns"] <= 16 or not 3 <= options["timeout"] <= 300
                or len({options[k] for k in columns}) != 4
                or not all(1 <= options[k] <= options["columns"] for k in columns)):
            raise TemplateError("旧模板参数无效")
        if "discovery" in spec:
            rule = spec["discovery"]
            if (not isinstance(rule, dict) or rule.get("method") != "udp-status"
                    or set(rule) - {"method", "namePrefix"}):
                raise TemplateError("旧模板发现参数无效")
            text(rule.get("namePrefix", ""), "名称前缀", 48, optional=True)
    else:
        raise TemplateError("旧模板格式无效")
    text(spec.get("name"), "模板名称", 48)
    if type(spec["schemaVersion"]) is not int or set(spec) - allowed or spec.get("panels", []) != []:
        raise TemplateError("旧模板字段无效")


def validate(raw, *, studio=False):
    if (
        not isinstance(raw, dict)
        or set(raw) != {"revision", "templates"}
        or type(raw["revision"]) is not int
        or not 1 <= raw["revision"] < 2**53
        or not isinstance(raw["templates"], dict)
        or len(raw["templates"]) > 100
        or (not studio and not BUILTINS.keys() <= raw["templates"].keys())
    ):
        raise TemplateError("模板库清单格式有误")
    result, names = {}, set()
    for key, data in raw["templates"].items():
        if not isinstance(key, str) or not SLUG.fullmatch(key):
            raise TemplateError("模板标识无效")
        if retired_template(data):
            # Older catalogs can still contain a passive UDP template. Never
            # bind its slug to an unrelated reader or drop a supported built-in.
            if key in BUILTINS:
                raise TemplateError("已有模板的协议、型号和厂商不能变更")
            check_archived_template(data)
            continue
        if key == "makera-cnc":
            raise TemplateError("已停用的模板标识不能重新使用")
        spec = normalize(data)
        if spec["name"].casefold() in names:
            raise TemplateError("模板库中有重名模板")
        if not studio and key in BUILTINS and identity(spec) != identity(BUILTINS[key]):
            raise TemplateError("已有模板的协议、型号和厂商不能变更")
        names.add(spec["name"].casefold())
        result[key] = spec
    return dict(revision=raw["revision"], templates=result)


def effective_id(slug, spec):
    # Preserve legacy IDs for the exact bundled definitions only. Even a
    # discovery-only change has a different key and cannot change a binding.
    if spec == BUILTINS.get(slug):
        return slug
    return versioned_id(slug, spec)


def packaged():
    return validate(json.loads(REGISTRY.read_bytes(), object_pairs_hook=unique_keys))


def installed(config):
    raw = config.get("officialCatalog")
    if raw:
        try:
            return validate(raw)
        except (TypeError, ValueError, RecursionError):
            pass
    return dict(revision=BASE_REVISION, templates=BUILTINS)


def official(config):
    return {effective_id(k, v): v for k, v in installed(config)["templates"].items()}


def subscriptions(config):
    data = config.get("templateSubscriptions", {})
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if STUDIO.fullmatch(k) and isinstance(v, dict)}


def active(config):
    result = official(config)
    for sid, source in subscriptions(config).items():
        try:
            specs = validate(source.get("catalog"), studio=True)["templates"]
            result.update({effective_id(sid + ":" + k, v): v for k, v in specs.items()})
        except (TypeError, ValueError, RecursionError):
            continue
    return result


def retained(config):
    used = {
        d.get("templateId")
        for d in configured(config)
        if isinstance(d.get("templateId"), str)
    }
    result = {}
    old = config.get("retainedTemplates", {})
    if isinstance(old, dict):
        for key, raw in old.items():
            if key not in used:
                continue
            try:
                spec = normalize(raw)
                slug = key.split("@")[0]
                sid, _, name = slug.rpartition(":")
                if (
                    (not sid or STUDIO.fullmatch(sid))
                    and SLUG.fullmatch(name)
                    and effective_id(slug, spec) == key
                ):
                    result[key] = spec
            except (TypeError, ValueError, RecursionError):
                continue
    return result


def preserve(config, changes):
    before = active(config) | retained(config)
    after = active(config | changes)
    held = {
        d["templateId"]: before[d["templateId"]]
        for d in configured(config)
        if d.get("templateId") in before and d["templateId"] not in after
    }
    # An unsubscription can remove the last evidence of an opaque retired
    # binding. Keep its inert definition so the original row stays untouched.
    retired = archived_bindings(config)
    for row in config.get("devices", ()):
        key = row.get("templateId")
        if isinstance(key, str) and key in retired:
            held[key] = retired[key]
    prior = config.get("retainedTemplates")
    if isinstance(prior, dict):
        held.update({k: v for k, v in prior.items() if retired_template(v)})
    return changes | dict(retainedTemplates=held)


def plan(config, bundle, sid=OFFICIAL):
    studio = sid != OFFICIAL
    data = validate(bundle, studio=studio)
    sources = subscriptions(config)
    current = validate(sources[sid]["catalog"], studio=True) if studio else installed(config)
    if data["revision"] < current["revision"]:
        raise TemplateError("收到较旧版本，已保留当前模板")
    if data["revision"] == current["revision"]:
        if data != current:
            raise TemplateError("同一版本的内容发生变化，已保留当前模板")
        return {}
    for key, spec in current["templates"].items():
        new = data["templates"].get(key)
        if (not new and not studio) or (new and identity(spec) != identity(new)):
            raise TemplateError("已有模板的设备身份发生变化，请使用新标识")
    if studio:
        sources[sid] = sources[sid] | dict(catalog=data)
        return preserve(config, dict(templateSubscriptions=sources))
    return preserve(config, dict(officialCatalog=data))


def publish(config, ids):
    """Publish only the administrator's explicit selection, as a frozen copy."""
    if (
        not isinstance(ids, list)
        or len(ids) > 100
        or not all(
            isinstance(k, str) and CUSTOM_ID.fullmatch(k) and k in config.get("templates", {})
            and not retired_template(config["templates"][k])
            for k in ids
        )
    ):
        raise TemplateError("请选择本机自建模板")
    revision = max(
        int(time.time() * 1000), config.get("publishedTemplates", {}).get("revision", 0) + 1
    )
    data = validate(
        dict(revision=revision, templates={"item-" + k[7:]: config["templates"][k] for k in ids}),
        studio=True,
    )
    if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_BYTES:
        raise TemplateError("模板库不能超过 512 KB，请减少选择数量")
    return data


class Updates:
    def __init__(self, config, lock, save, room=None):
        self.config, self.lock, self.save, self.room = config, lock, save, room
        self.busy = set()
        self.checked = {}
        self.checked_tick = {}
        self.errors = {}

    def status(self):
        def info(key):
            return dict(
                checked=self.checked.get(key),
                error=self.errors.get(key, ""),
                checking=key in self.busy,
            )

        peers = []
        if self.room:
            peers = [
                dict(node=v["node"], name=v["name"])
                for k, v in self.room.links.items()
                if self.room.connected(k)
            ]
        sources = []
        for sid, source in subscriptions(self.config).items():
            data = source.get("catalog", {})
            sources.append(
                dict(
                    id=sid,
                    name=source["name"],
                    url=source.get("url"),
                    peer=source.get("peer"),
                    revision=data.get("revision"),
                    count=sum(not retired_template(v) for v in data.get("templates", {}).values()),
                    **info(sid),
                )
            )
        published = self.config.get("publishedTemplates", {}).get("templates", {})
        return dict(
            automatic=self.config.get("autoTemplates", True) is True,
            revision=installed(self.config)["revision"],
            sources=sources,
            peers=peers,
            published=["custom-" + k[5:] for k, v in published.items() if not retired_template(v)],
            **info(OFFICIAL),
        )

    async def read(self, source):
        if source.get("peer"):
            if not self.room:
                raise TemplateError("配对主机不可用")
            try:
                return await self.room.template_catalog(source["peer"], source["key"], document)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    raise TemplateError(
                        "对方尚未发布模板，请先在对方的「分享模板」里发布"
                    ) from None
                raise
        return await download(source["url"]) if source else await download()

    async def subscribe(self, data):
        name = text(data.get("name"), "模板库名称", 40)
        if "url" in data:
            spec = dict(name=name, url=studio_url(data["url"]))
        else:
            link = (
                next(
                    (
                        v
                        for k, v in self.room.links.items()
                        if v["node"] == data.get("peer") and self.room.connected(k)
                    ),
                    None,
                )
                if self.room
                else None
            )
            if not link:
                raise TemplateError("请选择已连接的配对主机")
            spec = dict(name=name, peer=link["node"], key=link["key"])

        def check(sources):
            if len(sources) >= MAX_SOURCES:
                raise TemplateError("最多订阅 8 个工作室模板库")
            if any(
                name.casefold() == v["name"].casefold()
                or (v.get("url"), v.get("peer")) == (spec.get("url"), spec.get("peer"))
                for v in sources.values()
            ):
                raise TemplateError("模板库地址或名称重复")

        check(subscriptions(self.config))
        catalog = validate(await asyncio.wait_for(self.read(spec), 18), studio=True)
        if not catalog["templates"]:
            raise TemplateError("对方尚未发布模板")
        async with self.lock:
            sources = subscriptions(self.config)
            check(sources)
            sid = "studio-" + uuid.uuid4().hex
            sources[sid] = spec | dict(catalog=catalog)
            self.save(preserve(self.config, dict(templateSubscriptions=sources)))
            self.checked[sid] = int(time.time())
            self.checked_tick[sid] = monotonic()

    async def remove(self, sid):
        async with self.lock:
            sources = subscriptions(self.config)
            if not sources.pop(sid, None):
                raise TemplateError("订阅不存在")
            self.save(preserve(self.config, dict(templateSubscriptions=sources)))
            self.errors.pop(sid, None)
            self.checked.pop(sid, None)
            self.checked_tick.pop(sid, None)

    async def install_packaged(self):
        # Keep working offline when an application upgrade ships a newer
        # template bundle. Never downgrade a newer installed library.
        async with self.lock:
            if not self.config.get("autoTemplates", True):
                return
            try:
                data = packaged()
                if data["revision"] > installed(self.config)["revision"]:
                    self.save(plan(self.config, data))
            except (ValueError, TypeError, KeyError, RecursionError, OSError):
                self.errors[OFFICIAL] = "随附的模板库不可用，已保留本地版本"

    async def check(self, sid=OFFICIAL, *, automatic=False):
        if sid in self.busy or (automatic and not self.config.get("autoTemplates", True)):
            return
        source = {} if sid == OFFICIAL else subscriptions(self.config).get(sid)
        if source is None:
            raise TemplateError("订阅不存在")
        self.busy.add(sid)
        try:
            data = await asyncio.wait_for(self.read(source), 18)
            async with self.lock:
                if automatic and not self.config.get("autoTemplates", True):
                    return
                if sid != OFFICIAL and sid not in subscriptions(self.config):
                    return
                changes = plan(self.config, data, sid)
                if changes:
                    self.save(changes)
                self.errors.pop(sid, None)
        except TemplateError as exc:
            self.errors[sid] = str(exc)
        except (ValueError, TypeError, KeyError, RecursionError, httpx.HTTPError, OSError):
            self.errors[sid] = "更新失败，继续使用本地模板"
        finally:
            self.checked[sid] = int(time.time())
            self.checked_tick[sid] = monotonic()
            self.busy.discard(sid)

    async def run(self):
        await self.install_packaged()
        await asyncio.sleep(60)
        while True:
            for sid in [OFFICIAL, *subscriptions(self.config)]:
                if sid != OFFICIAL and sid not in subscriptions(self.config):
                    continue
                since = self.checked_tick.get(sid)
                if since is None or monotonic() - since >= (3600 if self.errors.get(sid) else 86400):
                    await self.check(sid, automatic=True)
            await asyncio.sleep(300)
