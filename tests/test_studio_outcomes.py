"""One physical run can have an initial failure and a later cancellation notice."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

from diagnostics import FAILED
from print_history import identifier
from printers import Printer
from studio_catalog import Catalog, coalesce
from studio_devices import Devices
from studio_outcomes import corrected
from test_studio_devices import StudioLab
import test_membership as membership

HMS = "HMS 05000100-0002000B"
KEY = "a" * 64
TITLE = "壳体底座"
JOB = identifier({"lan_task_id": "job-1"})


def history(n=1, state="CANCELLED", *, first=100, job=JOB):
    actor = str(n) * 64
    row = dict(id=7, device="a1", printer="A1", state=state, task=TITLE, layer=8,
               layers=21, progress=33, first=first, ended=first+10, seen=first+11, open=False,
               archived=False, errors=[FAILED, HMS] if state == "FAILED" else [HMS])
    stat = dict(connection=actor, title="f"*64, first=first, ended=first+10, state=state)
    value = dict(origin=actor, generation="d"*32, physical=KEY, row=row, job=job,
                 status=state.lower(), stat=stat, feedCount=0)
    return dict(id=actor, type="history", source=actor, author=actor, scope="studio", number=n, value=value,
                deleted=False, observed=row["seen"], revision=1, files=[])


def correction():
    old = history(state="FAILED")
    old["value"] = dict(old["value"], status="review", conflict=[old["value"], history()["value"]])
    return old


def viewer(*records):
    state = SimpleNamespace(records={r["id"]: r for r in records}, devices={KEY: {"revision": 2}})
    c = SimpleNamespace(state=state, ready=lambda: True, content=SimpleNamespace(visible=lambda r: not r["deleted"]),
                        work=SimpleNamespace(listing=lambda: []), printers=[])
    c.catalog = Catalog(c)
    c.devices = Devices(c, None)
    c.devices.configured = lambda: {KEY: {"id": "a1"}}
    c.devices.profile = lambda key: {"row": dict(serial="unit", code="test",
                                      certificate_sha256=hashlib.sha256(b"lab").hexdigest())}
    return c


def live(c, job="job-1", *, code=0, stale=False):
    now = time.time()
    client = SimpleNamespace(serial="unit", chain=[b"lab"], verified=True)
    data = dict(gcode_state="FAILED", lan_task_id=job, subtask_name=TITLE, print_error=code,
                total_layer_num=21, layer_num=0)
    device = SimpleNamespace(info={"id": "a1"}, lock=threading.Lock(), connected=True,
                             updated=now, state_updated=now-(60 if stale else 0),
                             updated_tick=time.monotonic(), state_tick=time.monotonic(),
                             client=client, code="test", data=data)
    c.printers[:] = [device]
    row = dict(id="a1", name="A1", kind="3d", task=TITLE, state="FAILED", online=True, updated=now,
               layers=21, layer=0, progress=0, errors=[FAILED, HMS], canReprint=False)
    return device, row


class Outcomes(unittest.TestCase):
    def test_corrected_own_report_and_other_observers_are_one_event(self):
        original = [correction(), history(2)]
        for observations in (original[:1], original, original[::-1]):
            with self.subTest(n=len(observations)):
                saved = deepcopy(observations)
                c = viewer(*observations)
                raw, = coalesce(observations)
                event, = c.catalog.events()
                self.assertEqual((event["id"], event["number"]), (raw["id"], raw["number"]))
                self.assertEqual(set(event["observations"]), {r["id"] for r in observations})
                result = c.catalog.project(event, device="a1")
                self.assertEqual((result["state"], result["errors"]), ("CANCELLED", [HMS]))
                self.assertFalse(result.get("review"))
                report = c.catalog.reports()
                self.assertFalse(report.incomplete)
                run, = report.rows
                self.assertEqual(run.state, "CANCELLED")
                self.assertEqual(observations, saved)
                self.assertEqual(coalesce(observations), [raw])

    def test_a_real_conflict_is_never_auto_resolved(self):
        for alter in (
            lambda v: v.update(job=None),
            lambda v: v.update(job="0"*24),
            lambda v: v.update(origin="c"*64),
            lambda v: v.update(generation="b"*32),
            lambda v: v.update(physical="b"*64),
            lambda v: v.update(status="finished"),
            lambda v: v["row"].update(task="other"),
            lambda v: v["row"].update(ended=200),
            lambda v: v["row"].update(id=8),
            lambda v: v["row"].update(open=True),
            lambda v: v["row"].update(errors=[]),
            lambda v: v["row"].update(errors=["实际故障", HMS]),
            lambda v: v["stat"].update(grams=18),
        ):
            disputed = correction()
            alter(disputed["value"]["conflict"][1])
            c = viewer(disputed)
            event, = c.catalog.events()
            self.assertTrue(c.catalog.project(event, device="a1")["review"])
            self.assertTrue(c.catalog.reports().incomplete)
        for message in ("喷嘴堵塞", "打印错误 · 0x00000001", "设备故障 HMS 05000100-0002000B"):
            disputed = correction()
            disputed["value"]["conflict"][0]["row"]["errors"].append(message)
            c = viewer(disputed)
            self.assertTrue(c.catalog.reports().incomplete)

    def test_unknown_author_or_ambiguous_corrections_never_override_a_result(self):
        for patch in (dict(author="9"*64), dict(author=None), dict(source=None)):
            disputed = dict(correction(), **patch)
            self.assertTrue(viewer(disputed).catalog.reports().incomplete)
        for field in ("first", "seen", "id"):
            disputed = correction()
            for value in disputed["value"]["conflict"]:
                value["row"].pop(field)
            self.assertIsNone(corrected(disputed))

    def test_overlapping_runs_are_not_ordered_by_arrival(self):
        for first in (100, 105):
            other = history(2, "FAILED", first=first, job="c"*24)
            for entries in ((other, history(first=105)), (history(first=105), other)):
                c = viewer(*entries)
                _, row = live(c)
                self.assertEqual(c.devices.observations([row])[0]["state"], "FAILED")

    def test_cold_monitor_uses_last_verified_identity_without_changing_the_adapter(self):
        c = viewer(correction(), history(2))
        printer, row = live(c)
        before = deepcopy((printer.data, row))
        view, = c.devices.observations([row])
        self.assertEqual((view["state"], view["errors"]), ("CANCELLED", [HMS]))
        self.assertEqual((row["updated"], view["studioRevision"]), (view["updated"], 2))
        self.assertFalse(view["canReprint"])
        self.assertEqual((printer.data, row), before)
        self.assertNotIn(JOB, str(view))

    def test_result_is_not_a_permission_or_a_denial(self):
        c = viewer(correction())
        for capability in (True, False, None):
            with self.subTest(canReprint=capability):
                _, row = live(c)
                if capability is None:
                    row.pop("canReprint")
                else:
                    row["canReprint"] = capability
                result, = c.devices.observations([row])
                self.assertEqual(result, dict(row, state="CANCELLED", errors=[HMS], studioRevision=2))
        _, row = live(c, stale=True)
        result, = c.devices.observations([dict(row, canReprint=True)])
        self.assertFalse(result["canReprint"])
        self.assertEqual(result["state"], "OFFLINE")

    def test_a_new_run_loss_of_identity_stale_state_or_a_fault_always_wins(self):
        for other in (history(2, "FAILED"), history(2, "FINISH"),
                      history(2, first=120, job="c"*24), history(2, first=125)):
            c = viewer(history(), other)
            _, row = live(c)
            self.assertEqual(c.devices.observations([row])[0]["state"], "FAILED")
        c = viewer(history())
        for kwargs in (dict(job=None), dict(job="job-2"), dict(code=13), dict(code="bad")):
            _, row = live(c, **kwargs)
            self.assertEqual(c.devices.observations([row])[0]["state"], "FAILED")
        for change in (dict(task="same plate, new name"), dict(layers=19), dict(layer=14), dict(progress=75),
                       dict(updated=time.time()-2), dict(errors=[FAILED, "真实故障"]), dict(state="RUNNING")):
            _, row = live(c)
            row.update(change)
            self.assertEqual(c.devices.observations([row])[0]["state"], row["state"])
        _, row = live(c, stale=True)
        view, = c.devices.observations([row])
        self.assertEqual(view["state"], "OFFLINE")
        self.assertFalse(view["online"] or view["canReprint"])


class SampledOutcomes(unittest.TestCase):
    """The sampler, adapter and dashboard do not run on the same clock tick."""

    def setUp(self):
        clock = patch("time.time", return_value=120.)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.c = viewer(correction())
        p = self.p = Printer.__new__(Printer)
        p.info, p.model, p.code = dict(id="a1", name="X2D", kind="3d"), "X2D", "test"
        p.lock = threading.Lock()
        p.client = Mock(serial="unit", chain=[b"lab"], verified=True)
        p.subscribed(p.client, None, 0, [], None)
        p.client.reset_mock()
        self.c.printers.append(p)
        self.report = dict(gcode_state="FAILED", lan_task_id="job-1", subtask_name=TITLE,
                           total_layer_num=21, layer_num=0, mc_percent=0, print_error=0,
                           hms=[dict(attr=0x05000100, code=0x0002000B)])
        self.send(**self.report)
        self.row = p.snapshot()

    def send(self, **fields):
        self.now.return_value += .25
        self.p.receive(None, None, SimpleNamespace(payload=json.dumps({"print": fields})))

    def view(self, row=None):
        return self.c.devices.observations([self.row if row is None else row])[0]

    def test_interleaved_telemetry_does_not_change_a_sampled_outcome(self):
        first = self.view()
        self.assertEqual((first["state"], first["errors"]), ("CANCELLED", [HMS]))
        for delta in (dict(nozzle_temper=33), dict(wifi_signal="-42dBm"), self.report,
                      dict(gcode_state="FAILED"), dict(bed_temper=21)):
            with self.subTest(delta=delta):
                self.send(**delta)
                self.assertGreater(self.p.updated, self.row["updated"])
                self.assertEqual(self.view(), first)
                self.assertEqual(self.view(self.p.snapshot())["state"], "CANCELLED")
        self.assertNotIn(JOB, str(first))
        self.assertNotIn("job-1", str(first))
        self.assertEqual(self.p.data["gcode_state"], "FAILED")
        self.assertEqual(self.row["state"], "FAILED")
        self.p.client.publish.assert_not_called()

    def test_intervening_change_and_reversion_cannot_bind_a_different_sample(self):
        for field, value in (("lan_task_id", "job-2"), ("subtask_name", "new"),
                             ("lan_task_id", "0"), ("total_layer_num", 99),
                             ("mc_percent", 48), ("layer_num", 21), ("hms", [])):
            with self.subTest(field=field):
                before = self.p.snapshot()
                self.send(**{field: value}, gcode_state="FAILED")
                self.assertEqual(self.view(before)["state"], "FAILED")
                self.send(**self.report)
                self.assertEqual(self.view(before)["state"], "FAILED")

    def test_specific_fault_and_freshness_always_win(self):
        self.send(print_error=0x03004005)
        self.assertEqual(self.view()["state"], "FAILED")
        self.assertIn("0x03004005", str(self.view(self.p.snapshot())["errors"]))
        self.now.return_value += 60
        self.assertEqual(self.view()["state"], "OFFLINE")
        self.p.subscribed(self.p.client, None, 0, [], None)
        self.send(**self.report)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_reappearing_job_name_cannot_hide_an_intervening_task(self):
        self.send(gcode_state="FAILED", subtask_name="different", lan_task_id="job-2")
        self.send(**self.report)
        self.send(nozzle_temper=42)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_reappearing_primary_id_is_ambiguous(self):
        self.send(gcode_state="FAILED", lan_task_id="0")
        self.send(**self.report)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_secondary_id_contradicts_a_reused_primary_id(self):
        self.send(subtask_id="other-1", gcode_state="FAILED")
        self.assertEqual(self.view(self.p.snapshot())["state"], "CANCELLED")
        self.send(subtask_id="other-2")
        self.send(nozzle_temper=42)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_file_name_changes_with_same_title_and_id(self):
        self.send(gcode_file="part1.gcode", nozzle_temper=39)
        self.assertEqual(self.view(self.p.snapshot())["state"], "CANCELLED")
        self.send(gcode_file="part2.gcode", nozzle_temper=40)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_split_identity_after_resubscribe_never_restores_the_old_cancellation(self):
        self.p.subscribed(self.p.client, None, 0, [], None)
        self.send(lan_task_id="job-2")
        self.assertFalse(self.p.data)
        self.assertEqual(self.p.state_updated, 0)
        self.send(**self.report)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")

    def test_supplementary_fields_and_hms_alone_do_not_invalidate_a_new_sample(self):
        self.send(gcode_state="FAILED", subtask_id="a", task_id="b", gcode_file="part1.gcode")
        self.send(task_id="b")
        self.send(hms=[])
        row = self.view(self.p.snapshot())
        self.assertEqual((row["state"], row["errors"]), ("CANCELLED", []))
        self.send(hms=self.report["hms"])
        row = self.view(self.p.snapshot())
        self.assertEqual((row["state"], row["errors"]), ("CANCELLED", [HMS]))

    def test_reused_id_after_explicit_new_run_cannot_borrow_prior_cancellation(self):
        self.send(gcode_state="PREPARE")
        self.send(gcode_state="RUNNING")
        self.send(**self.report)
        self.assertEqual(self.view()["state"], "FAILED")
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")
        self.p.subscribed(self.p.client, None, 0, [], None)
        self.send(**self.report)
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")
        newer = history(first=121)
        self.c.catalog = viewer(newer).catalog
        self.now.return_value = 135.
        self.send(**self.report)
        self.assertEqual(self.view(self.p.snapshot())["state"], "CANCELLED")

    def test_identity_only_packet_can_invalidate_but_never_create_a_history_entry(self):
        self.p.events.drain()
        self.send(lan_task_id="job-2")
        self.send(nozzle_temper=42)
        self.assertEqual(self.view()["state"], "FAILED")
        self.assertEqual(self.view(self.p.snapshot())["state"], "FAILED")
        self.assertTrue(all(item["identity"] == JOB for item in self.p.events.drain()))

    def test_old_sample_is_not_refreshed_by_subsequent_reports_or_a_new_subscription(self):
        self.now.return_value += 50
        self.send(**self.report)
        self.assertEqual(self.view()["state"], "FAILED")
        current = self.p.snapshot()
        self.p.subscribed(self.p.client, None, 0, [], None)
        self.send(**self.report)
        self.assertEqual(self.view(current)["state"], "FAILED")
        self.assertEqual(self.view(self.p.snapshot())["state"], "CANCELLED")


class Recovery(StudioLab):
    async def test_delayed_cancel_after_replication_then_cold_start_without_source(self):
        a, b, c = await self.devices()
        event = dict(device="test", printer="A1", task=TITLE, identity=JOB, progress=33, layer=8,
                     layers=21, errors=[], state="RUNNING", first=100, seen=100)
        a.history.record([event, dict(event, state="FAILED", first=110, seen=110, errors=[FAILED, HMS])])
        await a.catalog.tick()
        def last(center):
            return next(r for r in center.catalog.events() if r["value"]["job"] == JOB)
        first = last(b)
        self.assertEqual(first["value"]["status"], "failed")
        a.history.record([dict(event, state="CANCELLED", first=111, seen=111, corrects=110, errors=[HMS])])
        a.catalog.retry_at = 0
        await a.catalog.tick()
        self.assertEqual(last(b)["value"]["status"], "cancelled")
        self.assertEqual(last(c)["id"], first["id"])
        a.disconnect()
        b.disconnect()
        b = membership.reboot(self, "b").center
        b.printers.clear()
        self.enable_lan(b)
        self.wire("b", "bc")
        self.wire("c", "bc")
        await self.poll("bc")
        await b.tick()
        self.assertEqual(b.state.records[first["id"]]["value"]["status"], "review")
        self.assertEqual(last(b)["number"], first["number"])
        self.assertEqual(b.catalog.project(last(b))["state"], "CANCELLED")
        # The read model is not a receipt. Even a matching attempt must not
        # settle or resend a command whose result is still unknown.
        observed = last(b)
        event = dict(observed, value=dict(observed["value"], attempt="send"))
        task = dict(task=TITLE, physical=self.key, status="uncertain", changed=92, plate=1,
                    file={"sha": "6"*64}, attempt="send")
        with patch.dict(b.state.tasks, {"test-job": task}), patch.object(b.catalog, "events", return_value=[event]):
            def status():
                return next(t for t in b.tasks.board()["jobs"] if t["id"] == "test-job")["status"]
            self.assertEqual(status(), "uncertain")
            self.assertEqual(task["status"], "uncertain")
            task["status"] = "accepted"
            self.assertEqual(status(), "cancelled")
            self.assertEqual(task["status"], "accepted")
        printer = b.devices.dynamic[self.key]
        printer.data.update(gcode_state="FAILED", lan_task_id="job-1", print_error=0, subtask_name=TITLE,
                            mc_percent=0, layer_num=0, total_layer_num=21)
        printer.updated = printer.state_updated = time.time()
        row = dict(id=printer.info["id"], name="A1", state="FAILED", task=TITLE, updated=printer.updated,
                   online=True, layer=0, layers=21, kind="3d", errors=[FAILED, HMS])
        view, = b.devices.observations([row])
        self.assertEqual((view["state"], view["errors"]), ("CANCELLED", [HMS]))
        self.assertEqual(printer.data["gcode_state"], "FAILED")
        printer.client.publish.assert_not_called()
        # A newer run with the same name cannot use the old evidence.
        printer.data["lan_task_id"] = "job-2"
        self.assertEqual(b.devices.observations([row])[0]["state"], "FAILED")
