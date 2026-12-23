import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import nodes
from admin import management, persist


class NodeTests(unittest.TestCase):
    def test_identity_and_local_edits(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            path = root / "node.json"
            node = nodes.initialize(path, persist)
            original = nodes.source(node)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(nodes.initialize(path, persist), node)
            base = "http://127.0.0.1:8081"
            service = management({"devices": []}, [], root, 8081, identity=node)
            with TestClient(
                service, base_url=base, client=("127.0.0.1", 1234)
            ) as client:
                body = dict(
                    nodeId=node["nodeId"],
                    revision=node["revision"],
                    name="Pi A",
                    locationName="工作室 A",
                )

                def save(data, action="node"):
                    return client.post(
                        "/manage/" + action,
                        json=data,
                        headers={"origin": base, "x-labtender": "manage"},
                    ).status_code

                for action in ("node", "branding", "save", "remove", "test"):
                    self.assertEqual(save(body | dict(nodeId="other"), action), 403)
                for name in ("  ", "a" * 41, 23):
                    self.assertEqual(save(body | dict(name=name)), 400)
                self.assertEqual(save(body | dict(role="primary")), 400)
                self.assertEqual(
                    client.post("/manage/node", json=body).status_code, 403
                )
                with patch("admin.persist", side_effect=OSError):
                    self.assertEqual(save(body), 503)
                self.assertEqual(nodes.initialize(path, persist), node)
                self.assertEqual(save(body), 200)
                self.assertEqual(save(body), 409)
                saved = nodes.initialize(path, persist)
                self.assertEqual(nodes.source(saved), original)
                self.assertEqual(saved["locationName"], "工作室 A")
                self.assertEqual(saved["name"], "Pi A")
                self.assertFalse((root / "config.json").exists())

    def test_public_scope_and_sources(self):
        os.environ["LABTENDER_DEMO"] = "1"
        import app

        with TestClient(
            app.app, base_url="http://localhost", client=("127.0.0.1", 8888)
        ) as c:

            def read(endpoint):
                return c.get("/api/v1/" + endpoint).json()

            (node,) = read("nodes")
            self.assertEqual(node, read("nodes/" + node["nodeId"]))
            self.assertEqual(c.get("/api/v1/nodes/missing").status_code, 404)
            self.assertNotIn("network", node)
            self.assertNotIn("revision", node)
            self.assertEqual(node["devices"]["configured"], 3)
            self.assertEqual([r["kind"] for r in read("devices")], ["3d", "3d", "photo"])
            self.assertEqual(node["studioId"], read("studio")["id"])
            self.assertEqual(node["locationId"], read("locations")[0]["id"])
            for items in (
                read("devices"),
                read("materials")["items"],
                read("materials")["ribbons"],
                read("print-history")["items"],
            ):
                self.assertTrue(items)
                for item in items:
                    self.assertEqual(nodes.source(node), nodes.source(item))
            self.assertTrue(app.directory(private=True)[0]["network"]["lan"])
            cfg = dict(
                lan_management=True, interface="eth0", lan="192.0.2.0/24", devices=[]
            )
            service = management(
                cfg,
                [],
                None,
                8081,
                True,
                identity=app.identity,
                directory=app.directory,
                dashboard_access=app.can_manage,
            )
            with patch.object(app, "config", cfg), patch.object(
                app, "local", {"100.64.0.1": "tailscale0"}
            ), patch.object(app, "peers", {"100.64.0.2"}):
                with TestClient(
                    service,
                    base_url="http://100.64.0.1:8080",
                    client=("100.64.0.2", 1234),
                ) as remote:
                    self.assertEqual(remote.get("/manage/nodes").status_code, 403)
                    self.assertEqual(
                        remote.post(
                            "/manage/node",
                            json={},
                            headers={
                                "origin": "http://100.64.0.1:8080",
                                "x-labtender": "manage",
                            },
                        ).status_code,
                        403,
                    )
