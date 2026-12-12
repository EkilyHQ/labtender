import json
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from printers import normalize, Printer
from print_history import History


class DiagnosticsTests(TestCase):
    def setUp(self):
        p = self.p = Printer.__new__(Printer)
        p.client = Mock(serial="sample")
        p.info = dict(id="test")
        p.model = "A1"
        p.lock = Lock()
        p.subscribed(p.client, None, 0, [], None)
        self.log = History(":memory:")
        self.addCleanup(lambda: self.log.db and self.log.db.close())

    def send(self, **patch):
        payload = json.dumps({"print": patch})
        self.p.receive(None, None, SimpleNamespace(payload=payload))
        return self.p.snapshot()

    def flush(self):
        self.log.record(self.p.events.drain())
        return self.log.page({"test"})["items"]

    def test_stages_override_ambiguous_tables(self):
        for stage, reason in ((5, "gcode"), ("30", "gcode"), (16, "manual")):
            for code in (0, 0x03008001, "03008013", "0x03008001", str(0x03008013)):
                row = normalize(dict(gcode_state="PAUSE", stg_cur=stage, print_error=code))
                self.assertEqual(row["state"], "PAUSE")
                self.assertEqual(row["pauseReason"], reason)
                self.assertEqual(row["errors"], [])
        for code in (0x03008001, 0x03008013):
            row = normalize(dict(gcode_state="PAUSE", print_error=code))
            self.assertEqual(row["pauseReason"], "requested")
            self.assertEqual(row["statusCode"], f"0x{code:08X}")
            self.assertFalse(row["errors"])

    def test_faults_are_not_muted(self):
        for stage, code, text in [
            (6, 0x03008013, "耗材已用尽"),
            (16, 0x07008011, "AMS 耗材已用尽"),
            (30, 0x03008009, "热床温控异常"),
            (26, 0, "AMS 离线"),
            (0, 0x03008000, "暂停原因未知"),
            (5, 0x0BCD7654, "0x0BCD7654"),
        ]:
            row = normalize(dict(gcode_state="PAUSE", stg_cur=stage, print_error=code))
            self.assertIn(text, row["errors"][0])
            self.assertNotIn("pauseReason", row)
        self.assertNotIn("pauseReason", normalize(dict(gcode_state="PAUSE")))
        row = normalize(dict(gcode_state="PAUSE", stg_cur=30, print_error=0x03008013,
                             hms=[dict(attr=0x03000900, code=0x20002), dict(attr=1, code=42)]))
        self.assertEqual(len(row["errors"]), 2)
        self.assertIn("挤出阻力异常", row["errors"][0])
        self.assertIn("HMS 03000900-00020002", row["errors"][0])
        self.assertEqual(row["errors"][1], "HMS 00000001-0000002A")

    def test_pause_resume_and_terminal_record(self):
        self.send(gcode_state="RUNNING", subtask_name="sample", layer_num=10)
        self.send(gcode_state="PAUSE")
        start = self.p.updated
        self.send(stg_cur=30, print_error=0x03008013)
        current, = self.flush()
        self.assertTrue(current["open"])
        self.send(print_error=0)
        self.flush()
        resumed = self.send(gcode_state="RUNNING")
        self.assertFalse(resumed["errors"])
        self.assertNotIn("pauseReason", resumed)
        self.assertNotIn("phase", resumed["readings"])
        self.send(gcode_state="FINISH")
        end, = self.flush()
        self.assertEqual(end["lastPause"], dict(at=start, layer=10, reason="gcode", code="0x03008013"))
        self.assertEqual(end["state"], "FINISH")
        self.assertFalse(end["open"])

    def test_latest_pause_and_same_name_reprint(self):
        self.send(gcode_state="PAUSE", subtask_name="sample", layer_num=1,
                  stg_cur=16, print_error=0x03008001)
        self.send(gcode_state="RUNNING")
        self.send(gcode_state="PAUSE", stg_cur=5, layer_num=2)
        self.send(gcode_state="FAILED", print_error=0x0300400C)
        self.assertEqual(self.send(print_error=0)["state"], "CANCELLED")
        self.send(gcode_state="RUNNING", subtask_name="sample")
        self.send(gcode_state="FAILED")
        later, earlier = self.flush()
        self.assertEqual(earlier["state"], "CANCELLED")
        self.assertFalse(earlier["errors"])
        self.assertEqual(earlier["lastPause"]["layer"], 2)
        self.assertEqual(earlier["lastPause"]["reason"], "gcode")
        self.assertIsNone(earlier["lastPause"]["code"])
        self.assertNotIn("lastPause", later)
        self.assertEqual(later["state"], "FAILED")
        self.assertTrue(later["errors"])

    def test_old_cancellation_decodes_without_rewriting_or_hiding_hms(self):
        self.send(gcode_state="RUNNING", subtask_name="sample")
        self.send(gcode_state="FAILED")
        self.flush()
        db = self.log.connection()
        original = json.dumps(["打印失败，请检查打印机", "打印错误 0x0300400C",
                               "HMS 03000900-00020001"])
        with db:
            db.execute("UPDATE prints SET errors=?", (original,))
        row, = self.flush()
        self.assertEqual(row["state"], "CANCELLED")
        self.assertEqual(row["statusCode"], "0x0300400C")
        self.assertEqual(len(row["errors"]), 1)
        self.assertIn("挤出电机过载", row["errors"][0])
        self.assertNotIn("lastPause", row)
        self.assertEqual(tuple(db.execute("SELECT state,errors FROM prints").fetchone()),
                         ("FAILED", original))
