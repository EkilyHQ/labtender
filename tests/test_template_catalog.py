"""The public catalog is untrusted input. Tests never contact GitHub."""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

import admin
import mesh
import template_catalog as store
import template_sources as sources
from deploy.template_registry import build, REGISTRY
from device_templates import BUILTINS, TemplateError, catalog, prepare

HEADERS = {"Origin": "http://testserver", "X-Labtender": "manage"}
BASE = "bambu-a1"
CUSTOM = "custom-" + "a" * 32
METER = dict(
    schemaVersion=2,
    driver="http-json",
    category="温度",
    interval=15,
    name="气象站",
    metrics=[dict(label="温度", path="data.temp", unit="°C")],
    discovery=dict(method="mdns", service="_weather._tcp", namePrefix="Station"),
)
DEVICE = dict(
    templateId=BASE,
    model="A1",
    name="Lab",
    id="one",
    host="192.168.1.3",
    enabled=False,
    serial="TEST000012",
    code="PRIVATE1",
)
CFG = dict(
    devices=[DEVICE],
    lan="192.168.1.0/24",
    interface="eth0",
    templates={CUSTOM: METER | {"name": "工作室"}},
)


def bundle(revision=2):
    return dict(
        revision=revision, templates=copy.deepcopy(BUILTINS) | {"weather": copy.deepcopy(METER)}
    )


class Validation(unittest.TestCase):
    def test_published_fixture_matches_all_recipes(self):
        raw = REGISTRY.read_text(encoding="utf-8")
        self.assertEqual(build(json.loads(raw)["revision"]), raw)
        data = json.loads(raw)
        cfg = CFG | store.plan(CFG, data)
        self.assertEqual(store.plan(cfg, data), {})
        self.assertEqual(catalog(cfg)[BASE], BUILTINS[BASE])

    def test_reject_extra_fields_credentials_and_identity_changes(self):
        bad = bundle()
        for doc in [
            bad | {"revision": False},
            bad | {"url": "http://example"},
            bad | {"templates": {}},
            bad | {"templates": bad["templates"] | {CUSTOM: METER}},
            bad | {"templates": bad["templates"] | {"extra": METER}},
            bad | {"templates": bad["templates"] | {"weather": METER | {"host": "1.2.3.4"}}},
            bad
            | {
                "templates": bad["templates"] | {BASE: BUILTINS["princiao-smart-2-pro"] | {"name": "Changed"}}
            },
        ]:
            with self.assertRaises(TemplateError):
                store.plan(CFG, doc)
        with self.assertRaises(TemplateError):
            json.loads('{"revision":2,"revision":3}', object_pairs_hook=sources.unique_keys)

    def test_rule_change_applies_without_moving_devices_or_local_changes(self):
        cfg = copy.deepcopy(CFG)
        data = bundle()
        data["templates"][BASE]["discovery"]["models"].append("Demo extension")
        cfg.update(store.plan(cfg, data))
        self.assertEqual(store.plan(cfg, data), {})
        result = prepare(json.loads(json.dumps(cfg)))
        self.assertEqual(result[BASE], BUILTINS[BASE])
        latest = store.effective_id(BASE, data["templates"][BASE])
        self.assertEqual(result[latest], data["templates"][BASE])
        self.assertEqual(result[CUSTOM], CFG["templates"][CUSTOM])
        self.assertEqual(cfg["devices"], CFG["devices"])
        self.assertEqual(store.retained(cfg), {BASE: BUILTINS[BASE]})
        self.assertNotIn("PRIVATE", json.dumps(cfg["officialCatalog"]))
        with self.assertRaises(TemplateError):
            store.plan(cfg, bundle(1))
        with self.assertRaises(TemplateError):
            store.plan(cfg, bundle(2))

    def test_reader_changes_do_not_move_bound_devices_across_restarts(self):
        cfg = copy.deepcopy(CFG)
        data = bundle()
        data["templates"][BASE]["bindings"]["progress"] = "safe_progress"
        cfg.update(store.plan(cfg, data))
        key = store.effective_id(BASE, data["templates"][BASE])
        self.assertNotEqual(key, BASE)
        self.assertEqual(cfg["devices"][0], DEVICE)
        self.assertEqual(store.retained(cfg), {BASE: BUILTINS[BASE]})
        restored = json.loads(json.dumps(cfg))
        self.assertEqual(prepare(restored)[BASE], BUILTINS[BASE])
        self.assertEqual(prepare(restored)[key], data["templates"][BASE])
        self.assertNotIn(BASE, store.official(cfg))
        cfg["devices"][0]["templateId"] = key
        self.assertNotIn(BASE, catalog(cfg))
        cfg.update(store.plan(cfg, bundle(3)))
        self.assertEqual(cfg["devices"][0]["templateId"], key)
        self.assertIn(key, store.retained(cfg))
        self.assertEqual(store.official(cfg)[BASE], BUILTINS[BASE])

    def test_generic_metrics_are_reader_changes_even_when_protocol_is_identical(self):
        cfg = copy.deepcopy(CFG)
        cfg.update(store.plan(cfg, bundle()))
        key = store.effective_id("weather", METER)
        cfg["devices"].append(dict(templateId=key, model="HTTP JSON"))
        changed = bundle(3)
        changed["templates"]["weather"]["metrics"][0]["path"] = "other"
        cfg.update(store.plan(cfg, changed))
        self.assertIn(key, store.retained(cfg))
        self.assertEqual(catalog(cfg)[key]["metrics"][0]["path"], "data.temp")


class UpdateAPI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cfg = copy.deepcopy(CFG)
        self.service = admin.management(
            self.cfg, [], self.home, 8081, dashboard_access=lambda r: True
        )
        self.client = self.enterContext(TestClient(self.service))

    def records(self):
        return self.client.get("/manage/devices").json()

    def update(self, **data):
        return self.client.post(
            "/manage/template-updates",
            headers=HEADERS,
            json={"version": self.records()["version"]} | data,
        )

    def test_admin_only_fixed_destination_and_persistent_preference(self):
        self.assertFalse(mesh.permitted("POST", "/manage/template-updates"))
        self.assertEqual(self.client.post("/manage/template-updates", json={}).status_code, 403)
        with patch("template_catalog.download") as fetch:
            for bad in (
                {"url": "https://example"},
                {"automatic": 1},
                {"automatic": None},
                {"action": "start"},
            ):
                self.assertEqual(self.update(**bad).status_code, 400)
            self.assertEqual(self.update(version="stale").status_code, 409)
            self.assertFalse(self.update(automatic=False).json()["automatic"])
            self.assertFalse(json.loads((self.home / "config.json").read_bytes())["autoTemplates"])
            fetch.assert_not_called()

    def test_read_only_new_and_preserved_template_after_update(self):
        before = self.records()
        data = bundle()
        data["templates"][BASE]["bindings"]["progress"] = "safe_progress"
        with (
            patch("template_catalog.download", return_value=data),
            patch("admin.adapter") as adapter,
        ):
            self.assertEqual(self.update().json()["revision"], 2)
            after = self.records()
            self.assertNotEqual(after["version"], before["version"])
            self.assertEqual(after["editVersion"], before["editVersion"])
            self.assertEqual(after["devices"], before["devices"])
            self.assertEqual(after["templateUpdates"]["error"], "")
            self.assertFalse("PRIVATE" in json.dumps(after))
            self.assertEqual(
                catalog(json.loads((self.home / "config.json").read_bytes())), catalog(self.cfg)
            )
            self.assertTrue(next(t for t in after["templates"] if t["id"] == BASE)["retired"])
            for template in after["templates"]:
                if template["id"] == CUSTOM:
                    self.assertFalse(template["builtin"])
                    continue
                self.assertTrue(template["builtin"])
                r = self.client.post(
                    "/manage/templates/remove",
                    headers=HEADERS,
                    json=dict(version=after["version"], id=template["id"]),
                )
                self.assertEqual(r.status_code, 403)
            r = self.client.post(
                "/manage/save",
                headers=HEADERS,
                json=dict(version=after["version"], templateId=BASE),
            )
            self.assertEqual(r.status_code, 409)
            adapter.assert_not_called()

    def test_offline_bad_update_and_failed_writes_preserve_last_good(self):
        with patch("template_catalog.download", return_value=bundle()):
            self.update()
        before = (self.home / "config.json").read_bytes()
        for failure in (TimeoutError(), httpx.ConnectError("secret"), ValueError("secret")):
            with patch("template_catalog.download", side_effect=failure):
                response = self.update().json()
                self.assertIn("继续使用", response["error"])
                self.assertNotIn("secret", response["error"])
        with (
            patch("template_catalog.download", return_value=bundle(3)),
            patch("admin.persist", side_effect=OSError),
        ):
            self.assertTrue(self.update().json()["error"])
        self.assertEqual(self.records()["templateUpdates"]["revision"], 2)
        self.assertEqual(before, (self.home / "config.json").read_bytes())

    def test_external_config_edits_are_never_overwritten(self):
        path = self.home / "config.json"
        path.write_text('{"devices":[]}')
        with patch("template_catalog.download", return_value=bundle()):
            self.assertTrue(self.update().json()["error"])
        self.assertEqual(path.read_text(), '{"devices":[]}')
        self.assertNotIn("officialCatalog", self.cfg)

    def test_manual_migration_is_per_device_even_after_display_only_update(self):
        other = DEVICE | dict(id="two", serial="TEST000013", host="192.168.1.4")
        self.cfg["devices"].append(other)
        data = bundle()
        data["templates"][BASE].update(name="A1 新版", panels=["temperature"])
        with (
            patch("template_catalog.download", return_value=data),
            patch("admin.adapter") as factory,
        ):
            self.assertEqual(self.update().json()["revision"], 2)
            res = self.records()
            prior = next(t for t in res["templates"] if t["id"] == BASE)
            latest = prior["replacement"]
            self.assertTrue(latest.startswith(BASE + "@"))
            self.assertEqual(prior["definition"], BUILTINS[BASE])
            self.assertEqual([row["templateId"] for row in res["devices"]], [BASE, BASE])
            for i, expected in [("one", True), ("two", False)]:
                request = dict(version=self.records()["version"], id=i, templateId=latest)
                response = self.client.post("/manage/save", headers=HEADERS, json=request)
                self.assertEqual(response.status_code, 200, response.text)
                saved = json.loads((self.home / "config.json").read_bytes())
                defs = prepare(saved)
                self.assertEqual(BASE in defs, expected)
                self.assertEqual(BASE in [t["id"] for t in self.records()["templates"]], expected)
                self.assertEqual(
                    [r["templateId"] for r in saved["devices"]],
                    [latest, BASE if expected else latest],
                )
                self.assertEqual(saved["devices"][0]["code"], DEVICE["code"])
            factory.assert_not_called()

    def test_studio_lifecycle_keeps_local_and_pinned_editions_separate(self):
        args = dict(action="subscribe", name="共同工坊", url="https://studio.example/library.json")
        data = dict(revision=1, templates={BASE: BUILTINS[BASE]})
        with patch("template_catalog.download", return_value=data) as read:
            result = self.update(**args)
            self.assertEqual(result.status_code, 200, result.text)
            sid = result.json()["sources"][0]["id"]
            self.assertEqual(self.update(**args).status_code, 400)
            read.assert_awaited_once_with(args["url"])
        records = self.records()
        studio = next(t for t in records["templates"] if t["source"])
        key = studio["id"]
        self.assertTrue(key.startswith(sid + ":" + BASE + "@"))
        self.assertTrue(studio["builtin"])
        self.assertEqual(studio["source"], args["name"])
        r = self.client.post(
            "/manage/save",
            headers=HEADERS,
            json=dict(version=records["version"], id="one", templateId=key),
        )
        self.assertEqual(r.status_code, 200, r.text)
        changed = dict(revision=2, templates={BASE: BUILTINS[BASE] | dict(name="工作室第 2 版")})
        with patch("template_catalog.download", return_value=changed):
            self.assertEqual(
                self.update(action="check", id=sid).json()["sources"][0]["revision"], 2
            )
        records = self.records()
        self.assertEqual(records["devices"][0]["templateId"], key)
        prior = next(t for t in records["templates"] if t["id"] == key)
        self.assertTrue(prior["retired"])
        self.assertTrue(prior["replacement"].startswith(sid + ":"))
        self.assertEqual(self.update(action="remove", id=sid).json()["sources"], [])
        restored = json.loads((self.home / "config.json").read_bytes())
        self.assertNotIn("studio.example", json.dumps(restored))
        self.assertEqual(prepare(restored)[key], BUILTINS[BASE])
        self.assertEqual(restored["templates"], CFG["templates"])
        self.assertFalse(
            next(t for t in self.records()["templates"] if t["id"] == key)["replacement"]
        )

    def test_only_local_explicit_publication_and_no_credentials(self):
        self.assertEqual(self.client.get(mesh.TEMPLATES).status_code, 403)
        for ids in [[], [BASE], ["unknown"], ["custom-" + "b" * 32]]:
            if ids:
                self.assertEqual(self.update(action="publish", ids=ids).status_code, 400)
        self.assertEqual(self.update(action="publish", ids=[CUSTOM]).json()["published"], [CUSTOM])
        public = self.cfg["publishedTemplates"]
        self.assertEqual(list(public["templates"].values()), [CFG["templates"][CUSTOM]])
        self.assertNotIn("PRIVATE", json.dumps(public))
        self.assertNotIn("192.168", json.dumps(public))
        edit = self.client.post(
            "/manage/templates/save",
            headers=HEADERS,
            json=dict(
                version=self.records()["version"], id=CUSTOM, definition=METER | dict(name="编辑中")
            ),
        )
        self.assertEqual(edit.status_code, 200, edit.text)
        self.assertNotIn("编辑中", str(public))
        self.assertEqual(self.update(action="publish", ids=[]).json()["published"], [])
        self.assertGreater(self.cfg["publishedTemplates"]["revision"], public["revision"])

    def test_source_validation_and_subscription_failure_are_atomic(self):
        args = dict(action="subscribe", name="工坊", url="https://test.example/templates.json")
        with patch("template_catalog.download") as read:
            for value in (
                "http://example.org/x.json",
                "https://test.example/x.json?t=secret",
                "https://user@example.org/x.json",
                "https://foo.local/x.json",
                "https://127.0.0.1/x.json",
                "https://example.org:8000/x.json",
                "https://example.org/../x.json",
            ):
                self.assertEqual(self.update(**(args | dict(url=value))).status_code, 400)
            read.assert_not_called()
            self.assertEqual(
                self.update(action="subscribe", name="Test", peer="unknown").status_code, 400
            )
            for body in [
                dict(revision=1, templates={}),
                dict(revision=2, templates={"bad": METER | dict(host="10.0.0.1")}),
            ]:
                read.return_value = body
                self.assertEqual(self.update(**args).status_code, 400)
            read.side_effect = TimeoutError
            self.assertEqual(self.update(**args).status_code, 503)
        self.assertFalse(self.records()["templateUpdates"]["sources"])
        self.assertEqual(
            sources.studio_url("https://github.com/studio/team/blob/main/list.json"),
            "https://raw.githubusercontent.com/studio/team/main/list.json",
        )


class UpdateLoop(unittest.IsolatedAsyncioTestCase):
    async def test_official_transport_fallback_is_bounded_to_the_same_catalog(self):
        client = httpx.AsyncClient
        calls = []

        def serve(request):
            calls.append(str(request.url))
            self.assertEqual(request.method, "GET")
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.headers["accept-encoding"], "identity")
            if str(request.url) == sources.OFFICIAL_URL:
                if failure == 503:
                    return httpx.Response(503)
                raise failure
            self.assertEqual(
                str(request.url),
                "https://api.github.com/repos/EkilyHQ/labtender/contents/"
                "templates/registry/current.json?ref=main",
            )
            self.assertEqual(request.headers["accept"], "application/vnd.github.raw+json")
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(bundle()).encode()))

        def factory(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            self.assertFalse(kwargs["trust_env"])
            return client(transport=httpx.MockTransport(serve), **kwargs)

        for failure in (httpx.ConnectTimeout("raw"), httpx.ReadError("raw"), TimeoutError(), 503):
            with (
                self.subTest(error=failure),
                patch("template_sources.httpx.AsyncClient", side_effect=factory),
            ):
                calls.clear()
                cfg = copy.deepcopy(CFG)
                await store.Updates(cfg, asyncio.Lock(), cfg.update).check()
                self.assertEqual(calls, [sources.OFFICIAL_URL, sources.OFFICIAL_API_URL])
                self.assertEqual(cfg["officialCatalog"], store.validate(bundle()))
                self.assertEqual(cfg["devices"], CFG["devices"])

    async def test_failed_or_invalid_fallback_retains_previous_templates(self):
        client = httpx.AsyncClient
        calls = []

        def serve(request):
            calls.append(str(request.url))
            if str(request.url) == sources.OFFICIAL_URL or code == 0:
                raise httpx.ConnectTimeout("offline")
            return httpx.Response(code, stream=httpx.ByteStream(payload), headers=headers)

        def factory(**kwargs):
            return client(transport=httpx.MockTransport(serve), **kwargs)

        valid = json.dumps(bundle(3)).encode()
        with patch("template_sources.httpx.AsyncClient", side_effect=factory):
            for code, payload, headers in (
                (0, b"", {}),
                (302, b"", {"Location": "https://other.invalid/"}),
                (200, b" " * sources.MAX_BYTES + valid, {}),
                (200, valid, {"Content-Encoding": "gzip"}),
                (200, b'{"revision":1,' + valid[1:], {}),
                (200, b'{"revision":3,"templates":{}}', {}),
                (200, json.dumps(bundle(1)).encode(), {}),
            ):
                with self.subTest(code=code, size=len(payload), headers=headers):
                    calls.clear()
                    cfg = copy.deepcopy(CFG) | {"officialCatalog": store.validate(bundle())}
                    save = Mock()
                    updater = store.Updates(cfg, asyncio.Lock(), save)
                    await updater.check()
                    self.assertEqual(calls, [sources.OFFICIAL_URL, sources.OFFICIAL_API_URL])
                    self.assertIn(store.OFFICIAL, updater.errors)
                    save.assert_not_called()

    async def test_failed_studio_subscription_never_calls_official_fallback(self):
        import socket

        client = httpx.AsyncClient
        calls = []

        def serve(request):
            calls.append(request.headers["host"])
            raise httpx.ConnectTimeout("studio")

        def factory(**kwargs):
            return client(transport=httpx.MockTransport(serve), **kwargs)

        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=answer),
            patch("template_sources.httpx.AsyncClient", side_effect=factory),
        ):
            for url in ("https://studio.example/defs.json", sources.OFFICIAL_URL):
                with self.assertRaises(httpx.ConnectTimeout):
                    await sources.download(url)
        self.assertEqual(calls, ["studio.example", "raw.githubusercontent.com"])

    async def test_disabled_before_and_during_request(self):
        cfg = copy.deepcopy(CFG) | dict(autoTemplates=False)
        save = Mock()
        updater = store.Updates(cfg, asyncio.Lock(), save)
        with patch("template_catalog.download") as request:
            await updater.check(automatic=True)
            request.assert_not_called()

        async def download():
            cfg["autoTemplates"] = False
            return bundle()

        cfg["autoTemplates"] = True
        with patch("template_catalog.download", side_effect=download):
            await updater.check(automatic=True)
        save.assert_not_called()

    async def test_fetch_only_reviewed_url_no_redirect_or_oversize(self):
        client = httpx.AsyncClient
        requests = []

        def factory(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            self.assertFalse(kwargs["trust_env"])
            return client(transport=httpx.MockTransport(serve), **kwargs)

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield payload

        def serve(request):
            requests.append(str(request.url))
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.content, b"")
            return httpx.Response(
                code, headers={"Location": "https://other.invalid/"}, stream=Stream()
            )

        with patch("template_sources.httpx.AsyncClient", side_effect=factory):
            code, payload = 200, json.dumps(bundle()).encode()
            self.assertEqual(await sources.download(), bundle())
            payload = b" " * (store.MAX_BYTES + 1)
            with self.assertRaises(ValueError):
                await sources.download()
            code = 302
            with self.assertRaises(httpx.HTTPStatusError):
                await sources.download()
        self.assertEqual(requests, [sources.OFFICIAL_URL] * 3)

    async def test_studio_https_resolves_once_and_rejects_private_or_mixed_results(self):
        import socket

        url = "https://studio.example/defs.json"

        def record(value):
            return socket.AF_INET, socket.SOCK_STREAM, 6, "", (value, 443)

        client = httpx.AsyncClient

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"revision": 100}'

        def serve(request):
            self.assertEqual(request.url.host, "93.184.216.34")
            self.assertEqual(request.headers["host"], "studio.example")
            self.assertEqual(request.extensions["sni_hostname"], "studio.example")
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, stream=Stream())

        def factory(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            return client(transport=httpx.MockTransport(serve), **kwargs)

        with (
            patch.object(asyncio.get_running_loop(), "getaddrinfo") as dns,
            patch("template_sources.httpx.AsyncClient", side_effect=factory) as transport,
        ):
            for bad in (
                "127.0.0.1",
                "169.254.2.3",
                "192.168.1.4",
                "100.69.3.4",
                "224.0.0.251",
                "0.0.0.0",
            ):
                dns.return_value = [record("93.184.216.34"), record(bad)]
                with self.assertRaises(TemplateError):
                    await sources.download(url)
            transport.assert_not_called()
            dns.reset_mock()
            dns.return_value = [record("93.184.216.34")]
            self.assertEqual(await sources.download(url), {"revision": 100})
            dns.assert_awaited_once()

    async def test_unsubscribe_while_in_flight_cannot_restore_subscription(self):
        cfg = copy.deepcopy(CFG)
        sid = "studio-" + "c" * 32
        cfg["templateSubscriptions"] = {
            sid: dict(
                name="work",
                url="https://studio.example/defs.json",
                catalog=dict(revision=1, templates={"weather": METER}),
            )
        }
        updater = store.Updates(cfg, asyncio.Lock(), cfg.update)

        async def remove_before_finish(url):
            await updater.remove(sid)
            return dict(revision=2, templates={"weather": METER})

        with patch("template_catalog.download", side_effect=remove_before_finish):
            await updater.check(sid, automatic=True)
        self.assertEqual(updater.status()["sources"], [])

    async def test_offline_packaged_upgrade_also_pins_and_never_downgrades(self):
        cfg = copy.deepcopy(CFG)
        updater = store.Updates(cfg, asyncio.Lock(), cfg.update)
        newer = bundle(4)
        newer["templates"][BASE]["name"] = "修订版 A1"
        with (
            patch("template_catalog.packaged", return_value=newer),
            patch("template_catalog.download") as fetch,
        ):
            cfg["autoTemplates"] = False
            await updater.install_packaged()
            self.assertEqual(updater.status()["revision"], 1)
            cfg["autoTemplates"] = True
            await updater.install_packaged()
            self.assertEqual(updater.status()["revision"], 4)
            self.assertEqual(prepare(cfg)[BASE], BUILTINS[BASE])
            fetch.assert_not_called()
        await updater.install_packaged()
        self.assertEqual(updater.status()["revision"], 4)

    async def test_automatic_loop_updates_every_source_and_throttles_retries(self):
        cfg = copy.deepcopy(CFG)
        sid = "studio-" + "2" * 32
        studio_url = "https://example.org/library.json"
        cfg["templateSubscriptions"] = {
            sid: dict(
                name="studio",
                url=studio_url,
                catalog=dict(revision=1, templates={"weather": METER}),
            )
        }
        updater = store.Updates(cfg, asyncio.Lock(), cfg.update)
        now = 10**9
        count = 0

        async def step(interval):
            nonlocal now, count
            now += interval
            count += 1
            if now >= 10**9 + 86700:
                raise asyncio.CancelledError()

        calls = []

        async def read(url=None):
            calls.append((now, url))
            if not url and len(calls) == 1:
                raise OSError
            if not url:
                return bundle(revision=3)
            return dict(revision=7, templates={"weather": METER})

        with (
            patch("template_catalog.time.time", side_effect=lambda: 2 * 10**9 - now),
            patch("template_catalog.monotonic", side_effect=lambda: now),
            patch("template_catalog.download", side_effect=read),
            patch("template_catalog.asyncio.sleep", side_effect=step),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await updater.run()
        self.assertEqual([i - 10**9 for i, u in calls if u is None], [60, 3660])
        self.assertEqual([i - 10**9 for i, u in calls if u == studio_url], [60, 86460])
        self.assertEqual(updater.status()["revision"], 3)
        self.assertEqual(updater.status()["sources"][0]["revision"], 7)
        self.assertFalse(updater.status()["error"])
