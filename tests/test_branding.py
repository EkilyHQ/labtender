import base64
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from admin import management


class BrandingTests(unittest.TestCase):
    def test_persist_and_restore(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg = {"devices": [], "secret": "private"}
            app = management(cfg, [], home, 8081)
            url = "http://127.0.0.1:8081"
            with TestClient(app, base_url=url, client=("127.0.0.1", 3011)) as c:
                path = "/manage/branding"
                initial = c.get(path).json()
                self.assertEqual(initial["name"], "Labtender")
                self.assertNotIn("secret", initial)
                headers = {"Origin": url, "X-Labtender": "manage"}

                def save(body):
                    return c.post(path, headers=headers, json=body)

                self.assertEqual(c.post(path, json=initial).status_code, 403)
                for bad in [
                    {"name": "  "},
                    {"name": "a" * 33},
                    {"pixels": "not an image"},
                ]:
                    self.assertEqual(save(initial | bad).status_code, 400)
                pixels = base64.b64encode(bytes([30, 90, 70, 255]) * 128 * 128).decode()
                result = save(initial | {"name": "试验室", "pixels": pixels}).json()
                self.assertTrue(result["logo"].startswith("data:image/png;base64,"))
                self.assertEqual(save(initial).status_code, 409)
                on_disk = json.loads((home / "config.json").read_text())
                self.assertEqual(on_disk["branding"], result)
                self.assertEqual(on_disk["secret"], "private")
                renamed = save({"name": "Lab 2", "revision": result["revision"]}).json()
                self.assertEqual(renamed["logo"], result["logo"])
                self.assertIsNone(
                    save(renamed | {"name": "Labtender", "pixels": None}).json()["logo"]
                )
