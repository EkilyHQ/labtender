import json
from threading import Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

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

    def test_cancel_before_failure_and_zeroed_counters(self):
        self.send(gcode_state="RUNNING", subtask_name="part", mc_percent=64,
                  layer_num=12, total_layer_num=31)
        self.send(print_error="0300400C")
        self.send(nozzle_temper=204)
        row = self.send(gcode_state="FAILED", print_error=0, mc_percent=0,
                        layer_num=0, total_layer_num=0)
        self.assertEqual((row["state"], row["errors"]), ("CANCELLED", []))
        item, = self.flush()
        self.assertEqual(item["state"], "CANCELLED")
        self.assertEqual((item["progress"], item["layer"], item["layers"]), (64, 12, 31))
        self.assertEqual(self.send(gcode_state="IDLE")["state"], "IDLE")
        self.assertIsNone(self.p.events.terminal)
        self.assertEqual(self.send(gcode_state="FAILED")["state"], "FAILED")

    def test_cancel_after_failure_before_and_after_database_commit(self):
        for flush in (False, True):
            with self.subTest(flush=flush):
                self.send(gcode_state="RUNNING", subtask_name="sample", layer_num=3)
                self.send(gcode_state="FAILED", print_error=0,
                          hms=[dict(attr=0x03000900, code=0x20002)])
                ended = self.p.updated
                if flush:
                    first = self.flush()[0]
                    self.assertEqual(first["state"], "FAILED")
                self.send(gcode_state="FAILED", print_error=0)
                self.send(print_error=0x0300400C)
                live = self.send(print_error=0)
                self.assertEqual(live["state"], "CANCELLED")
                self.assertEqual(len(live["errors"]), 1)
                self.assertIn("HMS", live["errors"][0])
                items = self.flush()
                self.assertEqual(len(items), 2 if flush else 1)
                item = items[0]
                self.assertEqual(item["state"], "CANCELLED")
                self.assertEqual(item["errors"], live["errors"])
                self.assertEqual(item["ended"], ended)
                self.assertFalse(item["open"])
                if flush:
                    self.assertEqual(first["id"], item["id"])

    def test_reconnect_after_dismissal_without_id_requires_recent_matching_layers(self):
        fields = dict(subtask_name="part", layer_num=12, total_layer_num=31)
        self.send(gcode_state="RUNNING", **fields)
        self.send(gcode_state="FAILED", print_error=0x0300400C)
        self.flush()
        for changes, age, expected in [
            ({}, 0, "CANCELLED"), (dict(layer_num=11), 0, "FAILED"),
            (dict(total_layer_num=None), 0, "FAILED"),
            (dict(subtask_name="different"), 0, "FAILED"),
            ({}, 60, "FAILED"), (dict(task_id=45), 0, "FAILED"),
        ]:
            self.p.events.terminal = self.log.last_cancellation("test")
            self.p.events.terminal["seen"] -= age
            self.p.subscribed(self.p.client, None, 0, [], None)
            self.send(nozzle_temper=124)
            row = self.send(gcode_state="FAILED", print_error=0, **(fields | changes))
            self.assertEqual(row["state"], expected, (changes, age))

    def test_reconnect_with_identity_and_new_run(self):
        self.send(gcode_state="RUNNING", subtask_name="part", task_id=10)
        self.send(gcode_state="CANCELED")
        self.flush()
        self.p.subscribed(self.p.client, None, 0, [], None)
        row = self.send(gcode_state="FAILED", task_id=10, subtask_name="part")
        self.assertEqual(row["state"], "CANCELLED")
        self.assertEqual(self.send(gcode_state="FAILED", task_id=11)["state"], "FAILED")
        self.send(gcode_state="RUNNING", subtask_name="part", task_id=12)
        self.flush()
        self.assertIsNone(self.log.last_cancellation("test"))
        self.assertEqual(self.send(gcode_state="FAILED", print_error=0)["state"], "FAILED")

    def test_reconnected_report_must_not_contradict_the_cancelled_run(self):
        fields = dict(subtask_name="part", task_id=10, layer_num=12, total_layer_num=31, mc_percent=38)
        self.send(gcode_state="RUNNING", **fields)
        self.send(gcode_state="FAILED", print_error=0x0300400C)
        self.flush()
        for changes, expected in [
            (dict(layer_num=0, mc_percent=0), "CANCELLED"),
            (dict(layer_num=13), "FAILED"), (dict(total_layer_num=51), "FAILED"),
            (dict(mc_percent=74), "FAILED"),
        ]:
            self.p.events.terminal = self.log.last_cancellation("test")
            self.p.subscribed(self.p.client, None, 0, [], None)
            row = self.send(gcode_state="FAILED", print_error=0, **(fields | changes))
            self.assertEqual(row["state"], expected, changes)

    def test_real_fault_not_overwritten_by_late_notice(self):
        for code in (0x03004006, 0x0BCD7654):
            self.send(gcode_state="RUNNING", subtask_name="part")
            self.send(print_error=0x0300400C)
            row = self.send(gcode_state="FAILED", print_error=code)
            self.assertEqual(row["state"], "FAILED")
            self.flush()
            after = self.send(print_error=0x0300400C)
            self.assertEqual(after["state"], "FAILED")
            self.assertEqual(after["errors"], row["errors"])
            saved = self.flush()[0]
            self.assertEqual(saved["state"], "FAILED")
            self.assertIn(f"0x{code:08X}", " ".join(saved["errors"]))

    def test_cancel_to_idle_is_only_in_history(self):
        self.send(gcode_state="RUNNING", subtask_name="part")
        row = self.send(gcode_state="IDLE", print_error=0x0300400C)
        self.assertEqual((row["state"], row["errors"]), ("IDLE", []))
        item, = self.flush()
        self.assertEqual(item["state"], "CANCELLED")
        self.assertIsNone(self.p.events.terminal)

    def test_early_code_cleared_in_separate_packet_has_a_short_lifetime(self):
        for elapsed, expected in [(1, "CANCELLED"), (10, "FAILED")]:
            with patch("diagnostics.time.monotonic", return_value=100):
                self.send(gcode_state="RUNNING", subtask_name="sample")
                self.send(print_error=0x0300400C)
                self.send(print_error=0)
            with patch("diagnostics.time.monotonic", return_value=100 + elapsed):
                self.assertEqual(self.send(gcode_state="FAILED")["state"], expected)
            self.assertEqual(self.flush()[0]["state"], expected)

    def test_pending_cancel_cannot_cross_identity_or_resume(self):
        self.send(gcode_state="RUNNING", subtask_name="sample", task_id=1)
        self.send(print_error=0x0300400C)
        self.send(print_error=0)
        self.send(gcode_state="RUNNING", task_id=2)
        self.assertEqual(self.send(gcode_state="FAILED")["state"], "FAILED")
        self.send(gcode_state="PAUSE", subtask_name="sample")
        self.send(print_error=0x0300400C)
        self.send(gcode_state="RUNNING")
        self.assertEqual(self.send(gcode_state="FAILED")["state"], "FAILED")


class CalibrationTests(TestCase):
    def test_x2d_motion_precision_live_and_archived(self):
        from diagnostics import decode_history

        task = 'calibrate_motion_precision.gcode'
        for name in [task, '/sys/' + task.upper(), 'my_' + task, task + '.3mf', task + '.bak']:
            with self.subTest(name=name):
                expected = name in (task, '/sys/' + task.upper())
                live = normalize(dict(gcode_file=name, gcode_state='RUNNING'), 'X2D')
                self.assertEqual(live['calibration'], expected)
                old = dict(id=116, task=name, state='FINISH', errors=[])
                decode_history(old)
                self.assertEqual(bool(old.get('calibration')), expected)
                self.assertEqual((old['id'], old['task'], old['state']), (116, name, 'FINISH'))


    def test_calibration_alerts_and_prior_history(self):
        from diagnostics import decode_history
        from jobs import CurrentJob

        task = 'auto_cali_for_user_param.gcode'
        codes = ['HMS 03001100-00020001', 'HMS 03001000-00020001']
        data = dict(subtask_name=task, gcode_state='RUNNING', mc_percent=77,
                    stg_cur=0, spd_mag=100, total_layer_num=0,
                    hms=[dict(attr=a, code=0x20001) for a in (0x03001100, 0x03001000)])
        current = normalize(data, 'X2D')
        self.assertTrue(current['calibration'])
        self.assertEqual(current['state'], 'RUNNING')
        self.assertNotIn('speed', current['readings'])
        self.assertNotIn('phase', current['readings'])
        self.assertEqual(current['progress'], 77)
        self.assertEqual(current['errors'], [
            f'{axis} 轴共振频率偏低，同步带可能松动 · {code}'
            for axis, code in zip('YX', codes)
        ])
        current['online'] = True
        CurrentJob().observe(None, current)
        self.assertNotIn('jobId', current)
        old = dict(task=task, state='FINISH', errors=codes)
        decode_history(old)
        self.assertTrue(old['calibration'])
        self.assertEqual(old['errors'], current['errors'])
        self.assertEqual(old['state'], 'FINISH')
        self.assertEqual(old['task'], task)
        self.assertTrue(normalize(dict(gcode_file='/sys/auto_cali_for_user.gcode'))['calibration'])
        for name in [None, task + '.3mf', 'my_' + task, 'plate_1.gcode']:
            self.assertFalse(normalize(dict(data, subtask_name=name))['calibration'])
