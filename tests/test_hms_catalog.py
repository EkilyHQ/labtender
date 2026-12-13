import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import hms_catalog as hms
from diagnostics import decode_history
from printers import normalize
from print_history import History


CODE = "0500010000030006"


def document(label, version=123):
    rows = [
        {"ecode": CODE, "intro": label},
        {"ecode": CODE, "intro": "duplicate"},
        {"ecode": "0300100000020001", "intro": ""},
        {"ecode": "0700ab0000020001", "intro": "测试"},
    ]
    return json.dumps({"result": 0, "data": {
        "device_hms": {"ver": version, "zh-cn": rows},
        "device_error": {"zh-cn": [{"ecode": "03008001", "intro": "separate"}]},
    }}).encode()


class CatalogTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.object(hms, "ROOT", Path(folder.name)))
        hms.catalog.cache_clear()
        self.addCleanup(hms.catalog.cache_clear)
        hms.path("039").write_bytes(document("存储卡"))
        hms.path("20P").write_bytes(document("U盘"))

    def test_live_same_code_two_families_and_blank(self):
        data = dict(gcode_state="PAUSE", print_error=0x03008001, stg_cur=5,
                    hms=[dict(attr="05000100", code="00030006"),
                         dict(attr=0x03001000, code=0x20001),
                         dict(attr=0x0700AB00, code=0x20001),
                         dict(attr=0x12345678, code=0x1234)])
        for serial, expected in [("039example", "存储卡"), ("20pexample", "U盘")]:
            result = normalize(data, prefix=hms.family(serial))
            self.assertEqual(result["state"], "PAUSE")
            self.assertEqual(result["pauseReason"], "gcode")
            self.assertEqual(result["errors"], [
                expected + " · HMS 05000100-00030006", "HMS 03001000-00020001",
                "测试 · HMS 0700AB00-00020001", "HMS 12345678-00001234"])
            self.assertNotIn(serial, str(result))

    def test_retranslate_history_without_rewriting_or_crossing_devices(self):
        history = History(":memory:")
        db = history.connection()
        self.addCleanup(db.close)
        raw = json.dumps(["HMS 05000100-00030006", "旧解释 · HMS 0700AB00-00020001"])
        for key in ("a", "b"):
            db.execute("""INSERT INTO prints(device,printer,task,state,first,seen,errors,open)
                          VALUES(?, 'same', 'part', 'FINISH', 1, 2, ?, 0)""", (key, raw))
        result = history.page(set(), prefixes={"a": "039", "b": "20P"})
        for row, expected in zip(result["items"], ("U盘", "存储卡"), strict=True):
            self.assertEqual(row["errors"], [expected + " · HMS 05000100-00030006",
                                              "测试 · HMS 0700AB00-00020001"])
        self.assertEqual([r[0] for r in db.execute("SELECT errors FROM prints")], [raw, raw])

    def test_bad_or_missing_table_keeps_raw_and_saved_text(self):
        hms.path("039").write_bytes(b"bad")
        for prefix in ("039", "AAA"):
            row = dict(errors=["HMS 05000100-00030006", "原文 · HMS 03001000-00020001"])
            with self.assertLogs(level="WARNING"):
                decode_history(row, prefix)
            self.assertEqual(row["errors"], ["HMS 05000100-00030006", "原文 · HMS 03001000-00020001"])

    def test_explicit_sync_checks_data_before_replace(self):
        with patch.object(hms, "urlopen", return_value=io.BytesIO(document("新版", 124))) as get:
            hms.sync("039")
            self.assertEqual(get.call_args.args[0].full_url,
                             "https://e.bambulab.com/query.php?lang=zh-cn&d=039")
        for invalid in [b'{}', document("旧版"), b'null', b'{"result":1}', b'junk']:
            with patch.object(hms, "urlopen", return_value=io.BytesIO(invalid)):
                with self.assertRaises(hms.INVALID):
                    hms.sync("039")
            self.assertEqual(hms.path("039").read_bytes(), document("新版", 124))
        with patch.object(hms, "urlopen") as get:
            for invalid in ("../", "039123456789", "a"):
                with self.assertRaises(ValueError):
                    hms.sync(invalid)
            get.assert_not_called()
