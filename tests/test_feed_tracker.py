"""Isolated supply history, calibrated curves and prices. No broker or live files."""
import hashlib
import io
import json
import math
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import extrusion_index as ix
import feed_tracker as ft
import filament_analysis as analysis
import jobs
import materials
import print_history
import printers
import reprint
import slice_stats
import studio_report as sr
import supply_records
from test_reprint import fake_printer
from test_studio_report import hardware, record

A, B = "a"*24, "b"*24
RED = ft.Feed(slot=0, nozzle=1, tag=A, kind="PETG", rgb="FF0000")
BLUE = ft.Feed(slot=1, nozzle=1, tag=B, kind="PLA", rgb="0000FF")
MATERIAL = sr.Material(filament=1, nozzle=1, grams=10, kind="TPU", rgb="00FF00")
BODY = b"""; BambuStudio 02.08
; filament_density: 3.18309886184
; filament_diameter: 2
M83
T0
G1 X0 Y0 F600
; CHANGE_LAYER
; FEATURE: Outer wall
G1 X1 E10
; CHANGE_LAYER
; FEATURE: Inner wall
G1 X21 E100
G1 X41 E100
G1 X61 E600
G1 X81 E100
; CHANGE_LAYER
; FEATURE: Sparse infill
G1 X82 E90
"""


def arc():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        # Both observers recorded the identical file, even across a ZIP
        # timestamp boundary. A different file hash is a different observation.
        z.writestr(zipfile.ZipInfo("Metadata/plate_1.gcode"), BODY)
        z.writestr(zipfile.ZipInfo("Metadata/slice_info.config"), """<config><plate>
        <metadata key="index" value="1"/><metadata key="weight" value="10"/>
        <metadata key="prediction" value="50"/><metadata key="nozzle_diameters" value="0.4"/>
        <filament id="1" type="TPU" color="#00FF00" used_g="10" used_m="1"/>
        </plate></config>""")
    return jobs.Archive(buf, "private.gcode.3mf", 1)


def curves(raw=BODY):
    builder = ix.Builder()
    slice_stats.estimate(io.BytesIO(raw), indexer=builder)
    return ix.Index.model_validate(builder.result([dict(filament=i, grams=10, meters=1) for i in (1, 2)]))


class Extrusion(unittest.TestCase):
    def test_retract_absolute_reset_and_tool_changes(self):
        value = curves(BODY[:BODY.index(b"G1 X1 E10")] + b"""M82
G92 E100
G1 X1 E110
G1 E105
G92 E0
T1
G1 X2 E7
T0
G1 X3 E15
M83
G1 E-3
G1 E3
; FEATURE: Prime tower
G1 X4 E1
; FLUSH_START
G1 E10
G1 E-1
G1 E2
; FLUSH_END
; VFLUSH_START
;VG1 E4 F600
G1 E4 F600
; VFLUSH_END
; MACHINE_END_GCODE_START
G1 X9 E100
""")
        # 10 initial + (8 - 5 payback) + 1 tower + 11 purge + 4 virtual.
        self.assertEqual([c.points[-1][-1] for c in value.curves], [29_000, 7000])
        self.assertFalse(value.curves[0].verified)
        self.assertFalse(ft.allocate(MATERIAL, [(None, RED), (None, BLUE)], value))

    def test_retraction_repaid_across_layer_and_feature_boundaries_only_once(self):
        code = BODY[:BODY.index(b"G1 X1 E10")] + b"""G1 X1 E10
G1 E-3
; CHANGE_LAYER
G92 E0
; FEATURE: Prime tower
G1 X2 E5 F600
G1 E-2
; FLUSH_START
G1 E6 F60
; FLUSH_END
; FEATURE: Support
G1 E-1
G1 X3 E4
"""
        builder = ix.Builder()
        result = slice_stats.estimate(io.BytesIO(code), indexer=builder)
        self.assertAlmostEqual(result["model"], .10)
        self.assertAlmostEqual(result["tower"]["grams"], .02)
        self.assertAlmostEqual(result["flush"]["grams"], .04)
        self.assertAlmostEqual(result["support"], .03)
        self.assertAlmostEqual(builder.total[0], 19)
        self.assertEqual(result, slice_stats.estimate(io.BytesIO(code)))

    def test_nozzle_residue_shared_only_by_tools_on_same_hotend(self):
        for virtual in (False, True):
            code = b"""; BambuStudio 02.08
; nozzle_volume = 31.41592653589793,25
; filament_map = 1,1,2
; filament_density: 1,2,1
; filament_diameter: 2,2,2
;VT0 H-1
; CHANGE_LAYER
; FEATURE: Inner wall
G1 X1 Y2 E5 F90
T1
; FLUSH_START
G1 E7 F90
G1 E5 F90
; FLUSH_END
M621 S1A B
T2
; FLUSH_START
G1 E4 F90
; FLUSH_END
"""
            if virtual:
                code = code.replace(b"; FLUSH", b"; VFLUSH").replace(b"\nG1 E", b"\n;VG1 E")
            builder = ix.Builder()
            stats = slice_stats.estimate(io.BytesIO(code), indexer=builder)
            # Ten of the twelve flushed millimetres belong to tool 0.
            # Tool 2 uses a separate nozzle and inherits no other colour.
            self.assertAlmostEqual(stats["flush"]["grams"], 18*math.pi/1000)
            self.assertAlmostEqual(stats["flush"]["seconds"], 16*60/90)
            for tool, total in enumerate((15, 2, 4)):
                self.assertAlmostEqual(builder.total[tool], total)

    def test_long_layer_bounded_samples_and_no_compression_loss_at_end(self):
        value = curves(BODY.replace(b"G1 X61 E600", b"G1 X61 E.01\n"*60000))
        c = value.curves[0]
        self.assertTrue(c.verified)
        self.assertLessEqual(len(c.points), 18)
        self.assertEqual(ix.window(value, c, 2), (10_000, 910_000))
        self.assertEqual(c.points[-1][-1], 1_000_000)
        bad = value.model_dump()
        bad["curves"][0]["points"][-1][-1] = 0
        with self.assertRaises(ValueError):
            ix.Index.model_validate(bad)

    def test_reliable_position_or_time_otherwise_layer_bounds(self):
        v = curves()
        first = ft.Point(stamp=1, layer=1)
        at = ft.Point(stamp=15, previous=13, prevLayer=2, layer=2, start=10, end=18,
                      prevLine=12, line=13, progress=92)
        def split(point):
            parts = ft.allocate(MATERIAL, [(first, RED), (point, BLUE)], v)
            self.assertAlmostEqual(sum(p.grams for p in parts), 10)
            return parts[0]
        part = split(at)
        self.assertEqual(part.method, "position")
        self.assertAlmostEqual(part.grams, 1.6)
        self.assertAlmostEqual(part.low, 1.1)
        self.assertAlmostEqual(part.high, 2.1)
        at.line = at.prevLine
        self.assertEqual(split(at).method, "timing")
        self.assertAlmostEqual(split(at).grams, 2.1)
        at.line = 876543  # Firmware counter incompatible with physical lines.
        at.start = None
        p = split(at)
        self.assertEqual(p.method, "layer")
        self.assertAlmostEqual(p.grams, 4.6)
        self.assertAlmostEqual(p.low, .1)
        self.assertAlmostEqual(p.high, 9.1)
        self.assertFalse(ft.allocate(MATERIAL, [(first, RED), (at, BLUE), (at, RED)], v))

    def test_two_changes_in_one_layer_need_ordered_cursors(self):
        events = [(ft.Point(layer=1, stamp=1), RED)]
        for line, feed in [(13, BLUE), (15, RED)]:
            events.append((ft.Point(stamp=line, previous=line-1, prevLayer=2, layer=2,
                                    prevLine=line-1, line=line), feed))
        parts = ft.allocate(MATERIAL, events, curves())
        self.assertEqual([p.feed.tag for p in parts], [A, B, A])
        self.assertAlmostEqual(sum(p.grams for p in parts), 10)
        for p in parts:
            self.assertLessEqual(p.low, p.grams)
            self.assertGreaterEqual(p.high, p.grams)

    def test_wall_clock_unsafe_after_pause_speed_change_or_missing_sample(self):
        for interruption in ("normal", "pause", "speed", "gap"):
            events = print_history.Events()
            for t, layer, feed in [(1, 1, RED), (2, 2, RED), (4, 2, RED), (6, 2, BLUE),
                                   (7, 2, BLUE), (9, 2, BLUE), (12, 3, BLUE)]:
                state = "PAUSE" if interruption == "pause" and t == 7 else "RUNNING"
                speed = 2 if interruption == "speed" and t == 4 else 1
                events.put(dict(id="x"), dict(task="x", state=state, layer=layer, layers=3, progress=0, errors=[]),
                           dict(spd_lvl=speed), t + (5 if interruption == "gap" and t >= 7 else 0),
                           track=True, feed=feed.model_dump_json())
            windows = [x for row in events.drain() for x in row.get("windows", [])]
            self.assertEqual(len(windows), int(interruption == "normal"))


class History(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = print_history.History(self.dir / "history")
        self.addCleanup(lambda: self.db.connection().close())
        self.events = print_history.Events()

    def tick(self, at, layer, feed=None, *, line=None, progress=0, state="RUNNING", drain=True):
        self.events.put({"id": "a"}, dict(state=state, task="private", progress=progress,
                                        layer=layer, layers=3, errors=[]), dict(spd_lvl=2), at,
                        track=True, feed=feed.model_dump_json() if feed else None, line=line)
        if drain:
            self.db.record(self.events.drain())

    def finish(self):
        self.db.attach(1, "a", arc())
        self.tick(50, 3, state="FINISH")
        work = analysis.Ledger(self.db)
        p = work.next()[-1]
        raw = work.load(p)
        reply = analysis.Analyzer().run(raw, p.options(), lambda *_: None)
        self.assertTrue(work.store(p, analysis.decode(reply, p.options())))
        result = json.loads(work.cached(p.options()))
        self.assertTrue(result["detail"]["extrusion"]["curves"][0]["verified"])
        self.assertNotIn("points", self.db.connection().execute("SELECT data FROM plate_stats").fetchone()[0])
        return sr.local(self.db, hardware())

    def test_changed_colour_and_material_and_price_are_actual(self):
        self.tick(1, 1, RED)
        self.tick(2, 1, RED)
        source = self.finish()
        self.assertEqual(self.db.connection().execute("SELECT count(*) FROM supply_events").fetchone()[0], 1)
        result = sr.combine([source], 0, 0, {A: 300})["all"]
        self.assertEqual(result["extra"]["materials"], {"PETG": 10})
        self.assertEqual(result["palette"]["top"][0]["rgb"], "FF0000")
        self.assertEqual(result["extra"]["cost"], 3)
        self.assertNotIn("private", source.model_dump_json())

    def test_partial_price_matches_report_without_counting_peer_twice(self):
        self.tick(1, 2, BLUE.model_copy(update=dict(kind="TPU",rgb="00FF00")))
        source = self.finish()
        self.assertTrue(source.rows[0].supply.partial)
        prices = {B: 108.5}
        cost = supply_records.estimates(self.db,"a",[1],prices)[1]
        self.assertTrue(cost["inferred"])
        extra = sr.combine([source,source],0,0,prices)["all"]["extra"]
        self.assertAlmostEqual(extra["cost"],1.085)
        self.assertEqual(cost["amount"],extra["supply"]["inferredCost"])
        self.assertEqual(ft.portions([MATERIAL],source.rows[0].supply),[])

    def test_swap_within_burst_and_persistent_remote_projection(self):
        self.tick(1, 1, RED, drain=False)
        self.tick(4, 2, RED, line="12", drain=False, progress=83)
        self.tick(5, 2, BLUE, line="13", progress=85, drain=False)
        self.tick(6, 2, BLUE, line="14")
        source = self.finish()
        rows = self.db.connection().execute("SELECT timing FROM supply_events ORDER BY seq").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(json.loads(rows[1][0])["progress"], 85)
        self.assertEqual(json.loads(rows[1][0])["prevProgress"], 83)
        change = supply_records.read(self.db, 1, "a", 1, {})["events"][0]
        self.assertEqual(change["transition"], "refill")
        self.db.db.close()
        self.db = print_history.History(self.dir / "history")
        remote = sr.Source.model_validate_json(source.model_dump_json())
        result = sr.combine([remote, sr.local(self.db, hardware())], 0, 0, {A:100, B:300})["all"]
        self.assertEqual(result["finished"], 1)
        self.assertAlmostEqual(result["extra"]["cost"], 2.68)
        self.assertAlmostEqual(result["extra"]["priced"], 10)
        self.assertEqual(result["extra"]["supply"]["splits"], 1)
        self.assertAlmostEqual(result["extra"]["supply"]["costLow"], 2.58)  # 2.1 g + 7.9 g
        self.assertAlmostEqual(result["extra"]["supply"]["costHigh"], 2.78)  # 1.1 g + 8.9 g
        flat = sr.combine([source], 0, 0, {A: 200, B: 200})["all"]["extra"]
        self.assertAlmostEqual(flat["cost"], 2)
        self.assertIsNone(flat["supply"]["costHigh"])
        priced = sr.combine([source], 0, 0, {A: 100})["all"]["extra"]
        self.assertAlmostEqual(priced["supply"]["costLow"], .11)
        self.assertAlmostEqual(priced["supply"]["costHigh"], .21)
        self.assertAlmostEqual(result["extra"]["materials"]["PETG"], 1.6)
        self.assertAlmostEqual(result["extra"]["materials"]["PLA"], 8.4)
        self.assertEqual(result["palette"]["top"][0]["rgb"], "0000FF")

    def test_observers_bracket_same_change_and_conflicts_do_not_reprice(self):
        self.tick(1, 1, RED)
        self.tick(4, 2, RED, line=12)
        self.tick(5, 2, BLUE, line=13)
        narrow = self.finish()
        broad = narrow.model_copy(deep=True)
        b = broad.rows[0].supply
        b.split = ft.allocate(MATERIAL, [(None, RED), (ft.Point(
            stamp=5, previous=4, prevLayer=2, layer=2), BLUE)], curves())
        for sources in ([broad, narrow], [narrow, broad]):
            summary = sr.combine(sources, 0, 0, {A:100, B:300})["all"]
            self.assertEqual(summary["finished"], 1)
            extra = summary["extra"]
            self.assertAlmostEqual(extra["priced"], 10)
            self.assertAlmostEqual(extra["cost"], 2.68)
            self.assertAlmostEqual(extra["supply"]["costLow"], 1.18)
            self.assertAlmostEqual(extra["supply"]["costHigh"], 2.98)
        denied = broad.model_copy(deep=True)
        denied.rows[0].supply.split = ft.allocate(MATERIAL, [(None, RED), (ft.Point(
            stamp=5, previous=4, prevLayer=2, layer=2, prevLine=14, line=15), BLUE)], curves())
        for sources in ([narrow, denied, broad], [broad, denied, narrow], [narrow, broad, denied]):
            extra = sr.combine(sources, 0, 0, {A:100, B:300})["all"]["extra"]
            self.assertIsNone(extra["cost"])
            self.assertEqual(extra["supply"]["unsplit"], 1)

    def test_one_peer_has_manual_roll_other_does_not_infer_when_mixed(self):
        self.tick(1, 1, RED)
        known = self.finish()
        untagged = known.model_copy(deep=True)
        untagged.rows[0].supply.observed[0].tag = ""
        cost = lambda sources: sr.combine(sources, 0, 0, {A:100, B:300})["all"]["extra"]["cost"]
        for sources in ([known, untagged], [untagged, known]):
            self.assertEqual(cost(sources), 1)
        conflicting = known.model_copy(deep=True)
        conflicting.rows[0].supply.observed[0].tag = B
        self.assertIsNone(cost([untagged, known, conflicting]))
        mixed = known.model_copy(deep=True)
        mixed.rows[0].supply.observed.append(untagged.rows[0].supply.observed[0])
        self.assertIsNone(cost([known, mixed]))
        self.assertEqual(untagged.rows[0].supply.observed[0].tag, "")

    def test_repeated_report_uses_small_split_cache_and_manual_edits_invalidate(self):
        self.tick(1, 1, RED)
        self.tick(4, 2, RED, line=12)
        self.tick(5, 2, BLUE.model_copy(update={"tag": ""}), line=13)
        self.finish()
        with patch.object(ix.Index, "model_validate_json", wraps=ix.Index.model_validate_json) as parse:
            r = supply_records.read(self.db, 1, "a", 0, {A: 300})
            self.assertEqual(parse.call_count, 0)
            self.assertAlmostEqual(r["parts"][0]["cost"], .48)
            self.assertIsNone(r["parts"][1]["cost"])
            with self.db.db as db:
                db.execute("INSERT INTO supply_notes VALUES(1,2,?,1)", (B,))
            changed = sr.local(self.db, hardware())
            self.assertEqual(parse.call_count, 1)
            self.assertAlmostEqual(sr.combine([changed], 0, 0, {A:100, B:300})["all"]["extra"]["cost"], 2.68)
            result = supply_records.read(self.db, 1, "a", 0, {A: 50, B: 100})
            self.assertEqual(parse.call_count, 1)
            self.assertAlmostEqual(result["parts"][1]["cost"], .84)
            with self.db.db as db:
                db.execute("UPDATE supply_notes SET tag='',revision=revision+1 WHERE print_id=1 AND seq=2")
            r = supply_records.read(self.db, 1, "a", 0, {A: 300, B: 300})
            self.assertIsNone(r["parts"][1]["cost"])
            self.assertEqual(parse.call_count, 2)

    def test_unknown_line_and_no_rfid_no_guessed_price(self):
        self.tick(1, 1, RED)
        self.tick(4, 2, RED, line=0)
        self.tick(5, 2, BLUE.model_copy(update=dict(tag="")), line="0", progress=80)
        result = sr.combine([self.finish()], 0, 0, {A:100, B:300})["all"]["extra"]
        self.assertAlmostEqual(result["cost"], .46)
        self.assertAlmostEqual(result["priced"], 4.6)

    def test_reconnect_or_late_observation_never_prices_whole_roll(self):
        self.tick(1, 1, RED)
        self.events.new_session()
        self.tick(2, 2, BLUE)
        result = sr.combine([self.finish()], 0, 0, {A:100, B:300})["all"]
        self.assertIsNone(result["extra"]["cost"])
        self.assertEqual(result["extra"]["supply"]["partial"], 1)
        self.assertEqual(result["palette"]["count"], 0)

    def test_feed_first_seen_after_layer_one_cannot_price_whole_job(self):
        self.tick(1, 0, state="PREPARE")
        self.tick(2, 1)
        self.tick(3, 2, RED)
        self.assertTrue(self.finish().rows[0].supply.partial)

    def test_idle_between_distinct_prints_does_not_discard_a_new_trace(self):
        self.tick(-300, 0, state="IDLE")
        self.tick(1, 1, RED)
        self.assertFalse(self.finish().rows[0].supply.partial)

    def test_long_outage_within_same_session_is_unknown(self):
        self.tick(1, 1, RED)
        self.tick(80, 2, BLUE)
        self.tick(90, 3, state="FINISH")
        self.assertTrue(ft.load(self.db.db)[1].partial)

    def test_missing_telemetry_at_start(self):
        self.tick(1, 2, RED, progress=40)
        self.assertTrue(self.finish().rows[0].supply.partial)

    def test_legacy_keeps_v2_and_open_upgrade_run_is_partial(self):
        record(self.db, 10, 70)
        record(self.db, 80, None)
        with self.db.connection() as db:
            db.execute("INSERT INTO run_rolls VALUES (1, 'PLA','00B1B7',?)", (A,))
            db.execute("INSERT INTO plate_stats SELECT sha,1,2,? FROM slice_files",
                       (json.dumps({"materials": [{"kind":"PLA","grams":3,"rgb":"00B1B7"},
                                                   {"kind":"PLA","grams":2,"rgb":"123456"}],
                                    "flush":{},"tower":{}}),))
        self.db.db.close()
        self.db = print_history.History(self.dir / "history")
        result = sr.local(self.db, hardware())
        self.assertFalse(result.rows[0].pending)
        self.assertIsNone(result.rows[0].supply)
        self.assertIsNone(analysis.Ledger(self.db).next()[-1])
        self.assertEqual(sr.combine([result], 0, 0, {A:100})["all"]["extra"]["cost"], .3)
        import supply_records
        device = self.db.connection().execute("SELECT device FROM prints WHERE id=1").fetchone()[0]
        self.assertEqual(supply_records.estimates(self.db,device,[1,2],{A:100}),{1:dict(amount=.3,partial=True)})
        self.assertEqual(self.db.connection().execute("SELECT print_id,partial FROM run_supply").fetchone()[:], (2,1))
        self.assertEqual(self.db.connection().execute("SELECT tag FROM run_rolls").fetchone()[0], A)


class Acquisition(unittest.TestCase):
    def printer(self, model="A1"):
        p = fake_printer(model)
        p.events, p.reports = print_history.Events(), materials.Reports()
        p.cancel_until = 0
        p.data["ams"]["ams"][0]["tray"][0]["tray_uuid"] = "abcd123456781234"
        p.job = NS(archive=None)
        return p

    @staticmethod
    def push(p, **kwargs):
        p.receive(None, None, NS(payload=json.dumps({"print": kwargs})))

    def test_real_collector_partial_packets_and_false_command_echo(self):
        p = self.printer()
        self.push(p, gcode_state="RUNNING", mc_percent=0, layer_num=1,
                  subtask_name="a", ams_mapping=[0], ams=dict(p.data["ams"], tray_now="0"))
        self.push(p, command="project_file", ams_mapping=[1], subtask_name="other")
        self.push(p, ams=dict(tray_now="0"), mc_print_line_number="321")
        self.push(p, ams=dict(tray_now="2"), mc_print_line_number="322", layer_num=2)
        rows = print_history.collect([p])
        self.assertEqual(len(rows), 1)
        feeds = rows[0]["feeds"]
        self.assertEqual(len(feeds), 2)
        initial = ft.Feed.model_validate_json(feeds[0][1])
        self.assertEqual(initial.filament, 1)
        self.assertEqual(initial.tag, materials.digest("tray_uuid", "abcd123456781234"))
        self.assertNotIn("abcd123456781234", str(rows))
        self.assertEqual(feeds[1][0].prevLine, 321)
        self.assertIsNone(ft.Feed.model_validate_json(feeds[1][1]).filament)
        self.push(p, subtask_name="other", gcode_state="RUNNING", layer_num=1, ams=dict(tray_now="0"))
        self.assertIsNone(ft.Feed.model_validate_json(print_history.collect([p])[0]["feeds"][0][1]).filament)
        p.client.publish.assert_not_called()

    def test_x2d_selected_is_not_observed_and_mapping_uses_physical_nozzle(self):
        p = self.printer("X2D")
        plan = reprint.slice_plan(reprint_archive())
        obs = dict(state=33042, info=[dict(id=1, snow=0, star=3, info=1102),
                                       dict(id=0, snow=0xFF00, info=1534)])
        self.push(p, ams=dict(p.data["ams"], tray_now="0"), device=dict(extruder=obs),
                  vir_slot=p.data["vir_slot"], subtask_name="x", gcode_state="RUNNING", mc_percent=1, layer_num=1)
        selected = ft.selection(plan, [0,255], reprint.supplies(p.data, "X2D")[0], p.reports, "d"*64, 2)
        self.assertEqual([(r["filament"],r["nozzle"]) for r in selected["items"]], [(1,2),(3,1)])
        p.dispatch = dict(status="accepted", selected=("x", p.updated, selected))
        self.push(p, device=dict(extruder=obs | {"state": 2}))
        rows = print_history.collect([p])
        self.assertEqual(rows[0]["selection"], selected)
        self.assertNotIn("selected", p.dispatch)
        actual = [ft.Feed.model_validate_json(data) for _, data in rows[0]["feeds"]]
        self.assertEqual([(f.slot,f.nozzle) for f in actual], [(0,2),(255,1)])
        self.assertFalse(actual[1].tag)
        trace = ft.Track(partial=False, observed=actual,
                         selected=[ft.Feed.model_validate(v) for v in selected["items"]])
        mats = [sr.Material(kind="PLA", filament=1, nozzle=2, grams=10),
                sr.Material(kind="PLA", filament=3, nozzle=1, grams=10)]
        self.assertEqual(len(ft.portions(mats, trace)), 2)
        trace.observed = []
        self.assertFalse(ft.portions(mats, trace))
        p.client.publish.assert_not_called()

    def test_manual_and_normal_tool_change_or_same_color_refill(self):
        m2 = MATERIAL.model_copy(update={"filament":2})
        a = RED.model_copy(update={"filament": 1})
        b = RED.model_copy(update={"slot":1, "filament":2, "tag":B})
        t = ft.Track(partial=False, observed=[a, b])
        self.assertEqual([p.feed.tag for p in ft.portions([MATERIAL, m2], t)], [A,B])
        self.assertEqual(ft.explicit({"ams_mapping2":[dict(ams_id=0,slot_id=0),
                               dict(ams_id=255,slot_id=0)]},255), 2)
        self.assertIsNone(ft.explicit({"ams_mapping":[1,1]},1))
        self.assertFalse(ft.portions([MATERIAL,m2],ft.Track(partial=False, observed=[RED])))
        t.observed[1] = b.model_copy(update={"filament":1})
        part, = ft.portions([MATERIAL], t)
        self.assertEqual(part.method, "unsplit")
        self.assertEqual(part.feed.tag, "")
        self.assertEqual(part.feed.rgb, "FF0000")
        self.assertFalse(ft.portions([MATERIAL, MATERIAL], t))

    def test_operator_marks_are_idempotent_validated_against_backup(self):
        from deploy.mark_roll_sources import mark
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h = print_history.History(directory / "live.db")
        self.addCleanup(lambda: h.connection().close())
        record(h, 1, 10)
        with sqlite3.connect(directory/"history.sqlite3") as old:
            h.db.backup(old)
        old.close()
        row = (1, "PLA", "00B1B7", A)
        with h.db as db:
            db.execute("INSERT INTO run_rolls VALUES(?,?,?,?)", row)
        for name, body in [("aliases", []), ("inferred", [row])]:
            (directory/(name+".json")).write_text(json.dumps(body))
        self.assertEqual(mark(h.path,directory)["marked"],0)
        self.assertEqual(mark(h.path,directory,True)["marked"],1)
        self.assertEqual(mark(h.path,directory,True)["marked"],0)
        self.assertEqual(sr.local(h,hardware()).rows[0].inferred, 1)
        (directory/"aliases.json").write_text(json.dumps([(42, *row[1:])]))
        with self.assertRaises(ValueError):
            mark(h.path,directory,True)
        self.assertEqual(h.db.execute("SELECT * FROM run_rolls").fetchone()[:],row)


def reprint_archive():
    from test_reprint import archive
    return archive(dual=True)


def untagged(db):
    stream = print_history.Events()
    feed = RED.model_copy(update=dict(slot=255, tag=""))
    for when, state in ((100, "RUNNING"), (160,"FINISH")):
        stream.put({"id": "test"}, dict(state=state, task="private", progress=0, layer=1, layers=3, errors=[]),
                   {}, when, track=True, feed=feed.model_dump_json())
    db.record(stream.drain())
    db.attach(2, "test", arc())
    sr.local(db,hardware())
    sr.warm_next(db)


class Paired(unittest.IsolatedAsyncioTestCase):
    async def test_mapping_permission_manual_ledger_and_estimate(self):
        import test_host_plugins as paired
        import mesh
        from fastapi import Request
        await paired.Linked.asyncSetUp(self)
        untagged(self.b.db)
        @self.b.dashboard.get(mesh.REPORT)
        async def projection(req: Request):
            self.assertEqual(req.query_params["v"],"3")
            return sr.local(self.b.db,hardware("test"))
        catalog = "/manage/roll-weights"
        body = dict(label="studio-17", id="", grams=750, revision="")
        created = await self.local.post(catalog, json=body)
        self.assertEqual(created.status_code, 200, created.text)
        tag = created.json()["id"]
        self.assertEqual((await self.local.post(catalog,json=body)).status_code,409)
        self.assertEqual((await self.local.post(self.b.base+catalog,json=body)).status_code,404)
        await self.right.pull(paired.A.id)
        self.assertEqual(self.right.weights.public()[tag]["label"], "STUDIO-17")
        path = self.b.base+"/manage/history-links/2/feeds?device=test"
        read = await self.local.get(path)
        self.assertEqual(read.status_code,200,read.text)
        self.assertEqual(read.json()["events"][0]["feed"]["tag"], "")
        note = dict(revision=read.json()["revision"], seq=1, tag=tag, confirm=True)
        self.assertEqual((await self.local.post(path,json=note|dict(confirm=False))).status_code,422)
        written = await self.local.post(path,json=note)
        self.assertEqual(written.status_code, 200, written.text)
        self.assertEqual((await self.local.post(path,json=note)).status_code,409)
        actual = (await self.local.get(path)).json()
        self.assertTrue(actual["events"][0]["manual"])
        self.assertEqual(actual["parts"][0]["feed"]["tag"],tag)
        import supply_records
        cost_url = self.b.base+"/manage/history-links/costs?device=test&ids=2"
        self.assertEqual((await self.local.get(cost_url)).status_code, 200)
        self.assertEqual((await self.local.get(cost_url+",0")).status_code, 422)
        self.assertEqual(supply_records.estimates(self.b.db,"test",[2],{tag:100})[2], dict(amount=1,partial=False))
        self.assertEqual(supply_records.estimates(self.b.db,"test",[2],{}), {})
        self.assertNotIn(tag, self.b.db.db.execute("SELECT payload FROM supply_events").fetchone()[0])
        rolls = (await self.local.get(catalog+"?totals=true")).json()
        self.assertEqual(rolls["rolls"][tag]["remaining"],740)
        undo = await self.local.post(path, json=note|dict(tag="",revision=actual["revision"]))
        self.assertEqual(undo.status_code, 200)
        self.assertFalse((await self.local.get(path)).json()["events"][0]["manual"])
        cleared = await self.local.post(catalog,json=body|dict(id=tag,grams=None,revision=created.json()["revision"]))
        self.assertEqual(cleared.status_code,200)
        lookup = (await self.local.get(catalog+"?label=STUDIO-17")).json()
        self.assertEqual(lookup,cleared.json()|dict(registered=False))
        self.assertEqual((await self.local.post(catalog, json=body)).status_code,409)
        self.assertEqual((await self.local.post(catalog,json=body|dict(revision=lookup["revision"]))).status_code,200)
        self.assertTrue((await self.local.get(catalog+"?spool="+tag)).json()["registered"])
        self.a.printer.client.publish.assert_not_called()
        self.b.printer.client.publish.assert_not_called()

    async def test_backup_keeps_evidence_and_no_queues_after_offline_restore(self):
        import test_replication as replica
        await replica.Replicas.asyncSetUp(self)
        untagged(self.b.db)
        with self.b.db.db as db:
            db.execute("INSERT INTO supply_notes VALUES(2,1,?,1)", (A,))
        await replica.Replicas.rescan(self)
        self.assertEqual(self.sender.snapshot.spec["format"], 3)
        self.assertNotIn("supply", json.loads(self.sender.snapshot.studio)["documents"])
        self.assertEqual(self.receiver.receipt(self.pk)["phase"],"current")
        self.left.update(replica.fixtures.A,{})
        restored = self.temp / "restored"
        replica.restore(self.store,self.store.manifest_paths(self.node)[0],restored)
        fresh = print_history.History(restored / replica.HISTORY)
        self.addCleanup(fresh.connection().close)
        self.assertEqual(fresh.print_queues(["test"]),{})
        restored_run = next(r for r in sr.local(fresh,{}).rows if r.state=="FINISH")
        self.assertEqual(restored_run.supply.observed[0].tag,A)
        self.assertFalse(restored_run.supply.partial)
