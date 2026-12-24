"""Bambu LAN monitoring and explicit management actions. Never return raw MQTT payloads."""

import hashlib
import json
import secrets
import socket
import ssl
import time
from threading import Lock

import paho.mqtt.client as mqtt
from device_templates import LEGACY_PROFILES, runtime, supports
from camera import Camera
from diagnostics import CANCEL, diagnose, is_calibration, merge_diagnostics, number_code
from filament_catalog import MATERIAL_NAMES
from hms_catalog import family
from jobs import CurrentJob
import feed_tracker
from print_history import ACTIVE, JOB_IDS, Events, identifier
from materials import Reports, color_fields, tray_color
from telemetry import FIELDS, MODES, fresh_sample, fresh_telemetry, integer, objects, prompt_sound, readings


# Only these fields bind a dashboard failure to a particular terminal report.
# Temperature, wireless signal and other unrelated MQTT deltas arrive between
# the two-second sample and the (possibly remote) read of that sample.
JOB_FIELDS = (*JOB_IDS, "subtask_name", "gcode_file")
OUTCOME_FIELDS = (*JOB_FIELDS, "gcode_state", "print_error", "layer_num", "total_layer_num", "mc_percent", "hms")


def number(value, maximum=1000000):
    try:
        n = float(value)
        return round(n, 1) if 0 <= n <= maximum else None
    except (TypeError, ValueError):
        return None


def nozzle_sources(extruder):
    # snow encodes current unit and slot, unlike star (the next source).
    sources = {}
    for tool in extruder.get("info") or []:
        index, source = tool.get("id"), tool.get("snow")
        if type(index) is not int or index not in (0, 1) or type(source) is not int:
            continue
        if not 0 <= source <= 0xFFFF:
            continue
        unit, slot = divmod(source, 256)
        if slot > 3 or (unit >= 254 and slot != 0):
            continue
        # A configured external spool alone does not establish a feed.
        sensor = tool.get("info")
        if type(sensor) is int and not sensor & 2:
            continue
        key = (unit, slot)
        sources[key] = index + 1 if key not in sources else None
    return sources


def external_label(slot):
    return f"外置 {slot - 253}"


def trays(ams, external, model, extruder=None):
    extruder = (extruder or {}) if supports(model, "dual") else {}
    sources = nozzle_sources(extruder)
    # An explicit unloaded report overrides a stale global tray_now too.
    reported = any(type(t.get("snow")) is int and t.get("id") in (0, 1)
                   for t in extruder.get("info") or [])
    state = extruder.get("state")
    selected = 1 + ((state >> 8) & 1) if type(state) is int and state >= 0 else None

    def assign(item, unit, slot):
        nozzle = sources.get((unit, slot))
        if item["status"] == "loaded" and nozzle:
            item["nozzle"] = nozzle
        if reported and selected:
            item["active"] = item.get("nozzle") == selected

    if supports(model, "noFeeder"):
        ams = {"tray_now": ams.get("tray_now")}

    def bit(key, index):
        if key not in ams:
            return None
        return bool(int(str(ams[key]), 16) & (1 << index))

    result = []
    for unit in ams.get("ams") or []:
        uid = int(unit["id"])
        for tray in unit.get("tray") or []:
            slot = int(tray["id"])
            index = uid * 4 + slot
            active = str(ams.get("tray_now")) == str(index)
            present = bit("tray_exist_bits", index)
            reading = bit("tray_reading_bits", index)
            kind = "AMS Lite" if supports(model, "amsLite") else "AMS"
            item = material(tray, f"{kind} {uid+1} · {slot+1}", active)
            if reading:
                item.update(status="reading", type=None, color=None, remaining=None)
            elif present is False and not active:
                item.update(status="empty", type=None, color=None, remaining=None)
            if not item["type"]:
                item.pop("colorName", None)
                item.pop("materialName", None)
            if not supports(model, "remaining") or not bit("tray_is_bbl_bits", index) or not item["type"]:
                item["remaining"] = None
            assign(item, uid, slot)
            result.append(item)
    for index, tray in enumerate(external):
        if tray and (tray.get("tray_type") or tray.get("tray_info_idx")):
            slot = integer(tray.get("id"), 255)
            label = (external_label(slot) if supports(model, "dual") and slot in (254, 255)
                     else f"外置 {index + 1}")
            item = material(
                tray,
                label,
                str(ams.get("tray_now")) == "254"
                and str(tray.get("id", 254)) == "254",
            )
            unit = str(tray.get("id"))
            if unit in ("254", "255"):
                assign(item, int(unit), 0)
            result.append(item)
    return result


def material(tray, label, active):
    item = dict(
        label=label,
        status="loaded" if tray.get("tray_type") else "unknown",
        active=active,
        type=tray.get("tray_type") or None,
        color=tray.get("tray_color") if tray.get("tray_color") != "00000000" else None,
        remaining=(
            number(tray.get("remain"), 100) if not label.startswith("外置") else None
        ),
    )
    if item["type"]:
        fields = tray_color(tray, item)
        profile = fields["profile"]
        if isinstance(profile, str) and profile.upper() in MATERIAL_NAMES:
            item["materialName"] = MATERIAL_NAMES[profile.upper()]
        name = color_fields(fields).get("colorName")
        if name:
            item["colorName"] = name
    return item


def normalize(data, model=None, *, prefix=""):
    temps = {}
    for key in ("nozzle", "bed", "chamber"):
        actual = number(data.get(key + "_temper"), 500)
        target = number(data.get(key + "_target_temper"), 500)
        if actual is not None or target is not None:
            temps[key] = [actual, target]
    chamber = data.get("device", {}).get("ctc", {}).get("info", {}).get("temp")
    if "chamber" not in temps and isinstance(chamber, int) and chamber >= 0:
        actual = number(chamber & 0xFFFF, 150)
        if actual is not None:
            temps["chamber"] = [
                actual,
                number(chamber >> 16, 150) if chamber >> 16 else None,
            ]
    if model and not supports(model, "chamber"):
        temps.pop("chamber", None)
    if supports(model, "dual"):
        for item in data.get("device", {}).get("extruder", {}).get("info", []):
            value = item.get("temp")
            if (
                item.get("id") in (0, 1)
                and isinstance(value, int)
                and value >= 0
                and (value & 65535) <= 500
            ):
                temps["tool" + str(item["id"])] = [
                    value & 65535,
                    number(value >> 16, 500),
                ]
    task = data.get("subtask_name") or data.get("gcode_file")
    calibration = is_calibration(task)
    info = readings(data, model, temps)
    if calibration:
        info.pop("speed", None)
        if info.get("phase") == "打印中":
            info.pop("phase")
    return dict(
        **diagnose(data, prefix),
        readings=info,
        task=task,
        calibration=calibration,
        progress=number(data.get("mc_percent"), 100),
        layer=number(data.get("layer_num")),
        layers=number(data.get("total_layer_num")),
        minutes=number(data.get("mc_remaining_time")),
        temperatures=temps,
        materials=trays(
            data.get("ams") or {}, data.get("vir_slot") or [data.get("vt_tray")], model,
            data.get("device", {}).get("extruder"),
        ),
    )


def mapped_report(patch, profile):
    """Apply declared scalar bindings before merging incremental reports."""
    if not profile.bindings:
        return patch
    converted = patch.copy()
    for destination, source in profile.bindings:
        converted.pop(destination, None)
        if source in patch:
            value = patch[source]
            converted[destination] = value if type(value) in (str, float, int) else None
    return converted


class VerifiedClient(mqtt.Client):
    # Bambu printer certificates identify the device by serial, not its DHCP address.
    def _ssl_wrap_socket(self, sock):
        tls = self.context.wrap_socket(sock, server_hostname=self.serial)
        if self.pin and hashlib.sha256(tls.getpeercert(True)).hexdigest() != self.pin:
            tls.close()
            raise ssl.SSLError("Unexpected printer certificate")
        # CPython 3.12 has no public chain API. Keep the validated leaf
        # and the normal CA store in that case. Never bypass verification.
        self.chain = (tls.get_verified_chain() if hasattr(tls, "get_verified_chain")
                      else [tls.getpeercert(True)])
        self.verified = True
        return tls


class Printer:
    def __init__(self, config, ca, profile=None):
        self.info = {k: config[k] for k in ("id", "name")}
        self.model = config.get("model", config["name"].split()[-1])
        self.profile = profile or LEGACY_PROFILES[self.model]
        self.info.update(model=self.model, kind="3d")
        self.camera = Camera(self)
        self.job = CurrentJob()
        self.reports = Reports()
        self.events = Events()
        self.job_generation = 0
        self.host = config["host"]
        self.ca, self.code = ca, config["code"]
        self.lock = Lock()
        self.data = {}
        self.updated = self.requested = self.state_updated = 0
        self.updated_tick = self.state_tick = None
        self.requested_tick = None
        self.dispatch = None
        self.switch_next = {}
        self.studio_observed = {}
        self._field_ticks = {}
        self.studio_outcome_after = 0
        self._observed_job = {}
        self.photo_light_owner = None
        self.connected = False
        # Two collectors can subscribe to one printer. Give each live client
        # its own opaque, broker-compatible ID and reuse it on reconnect.
        c = self.client = VerifiedClient(mqtt.CallbackAPIVersion.VERSION2,
                                         client_id="lt" + secrets.token_hex(10))
        c.verified = False
        c.serial = config["serial"]
        c.context = ssl.create_default_context(cafile=str(ca))
        c.pin = config.get("certificate_sha256")
        if c.pin:
            # Older printer CAs omit keyUsage. Keep CA and serial checks and
            # additionally require an independently verified leaf fingerprint.
            c.context.verify_flags &= ~ssl.VERIFY_X509_STRICT
        c.tls_set_context(c.context)
        c.username_pw_set("bblp", config["code"])
        c.reconnect_delay_set(2, 60)
        c.on_connect = self.connect
        c.on_disconnect = self.disconnect
        c.on_message = self.receive
        c.on_subscribe = self.subscribed

    def enrollment_pin(self):
        """Probe only during enrollment. Never send MQTT credentials on this socket."""
        if self.client.pin:
            return None
        context = ssl.create_default_context(cafile=str(self.ca))
        context.verify_flags |= ssl.VERIFY_X509_STRICT

        def handshake():
            with socket.create_connection((self.host, 8883), timeout=5) as sock:
                with context.wrap_socket(sock, server_hostname=self.client.serial) as tls:
                    return hashlib.sha256(tls.getpeercert(True)).hexdigest()

        try:
            handshake()
        except ssl.SSLCertVerificationError as exc:
            if exc.verify_code != 92:  # X509_V_ERR_CA_CERT_MISSING_KEY_USAGE
                raise
            # Keep trusted roots and hostname verification. Never modify MQTT's context.
            context.verify_flags &= ~ssl.VERIFY_X509_STRICT
            return handshake()
        return None

    def start(self):
        self.client.connect_async(self.host, 8883, 30)
        self.client.loop_start()

    def stop(self):
        self.client.disconnect()
        self.client.loop_stop()

    def connect(self, client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe(f"device/{client.serial}/report")

    def disconnect(self, *args):
        with self.lock:
            self.connected = False
            self.photo_light_owner = None

    def subscribed(self, client, userdata, mid, reasons, props):
        if not any(r.is_failure for r in reasons):
            with self.lock:
                self.data = {}
                self.state_updated = 0
                self.updated_tick = self.state_tick = None
                self.studio_observed = {}
                self._field_ticks = {}
                self.cancel_until = 0
                self.job_generation = getattr(self, "job_generation", 0) + 1
                if not hasattr(self, "reports"):
                    self.reports = Reports()
                if not hasattr(self, "events"):
                    self.events = Events()
                self.events.new_session()
                self.feeder_seen = False
                self.reports.slots.clear()
                self.connected = True
                self.refresh()

    def refresh(self):
        self.requested, self.requested_tick = time.time(), time.monotonic()
        self.client.publish(
            f"device/{self.client.serial}/request",
            json.dumps({"pushing": {"sequence_id": "0", "command": "pushall"}}),
        )

    def _light_mode(self):
        modes = [item.get("mode") for item in objects(self.data.get("lights_report"))
                 if item.get("node") == "chamber_light"]
        return modes[0] if len(modes) == 1 else None

    def photo_light(self, owner, on):
        # Only this exposure can undo its on command. A manual switch takes priority.
        return self._switch("light", on, owner=owner)

    def light_delay(self):
        with self.lock:
            return max(0, getattr(self, "switch_next", {}).get("light", 0) - time.monotonic())

    def photo_light_state(self, owner):
        with self.lock:
            if self.photo_light_owner is not owner:
                return None
            return self._light_mode()

    def set_chamber_light(self, on, *, sequence=None):
        return self._switch("light", on, sequence=sequence)

    def set_prompt_sound(self, on, *, sequence=None):
        return self._switch("sound", on, sequence=sequence)

    def _switch(self, control, on, *, owner=None, sequence=None):
        """Send one fixed command only when telemetry confirms the opposite state."""
        if type(on) is not bool:
            raise ValueError
        with self.lock:
            if not (self.connected and self.client.verified and
                    fresh_telemetry(self) and "gcode_state" in self.data):
                return False
            sequence = sequence or str(time.time_ns() % 1000000000)
            if control == "sound":
                current = prompt_sound(self.data)
                if current is None or current == on:
                    return False
                payload = {"print": dict(sequence_id=sequence, command="print_option",
                                         sound_enable=on)}
            elif control == "light":
                if owner is not None and not on and self.photo_light_owner is not owner:
                    return False
                if self._light_mode() != ("off" if on else "on"):
                    return False
                payload = {"system": dict(
                    sequence_id=sequence, command="ledctrl", led_node="chamber_light",
                    led_mode="on" if on else "off", led_on_time=500, led_off_time=500,
                    loop_times=0, interval_time=0)}
            else:
                raise ValueError
            sent = self._send_control(control, payload)
            if sent and control == "light":
                self.photo_light_owner = owner
                if owner is not None:
                    self.requested = 0
            return sent

    def can_speed_locked(self, level, job_id, previous):
        task = self.data.get("subtask_name") or self.data.get("gcode_file")
        return (type(level) is int and level in MODES and type(previous) is int and previous in MODES
                and level != previous and self.connected and self.client.verified and
                fresh_telemetry(self) and
                self.data.get("gcode_state") == "RUNNING" and
                task and not is_calibration(task) and job_id and job_id == self.job.token and
                self.job.identity and self.job.identity[0] == task and
                self.job.identity[2] == self.job_generation and
                integer(self.data.get("spd_lvl")) == previous)

    def set_speed(self, level, job_id, previous, *, sequence=None):
        if (type(level) is not int or level not in MODES or
                type(previous) is not int or previous not in MODES or level == previous):
            raise ValueError
        with self.lock:
            if not self.can_speed_locked(level, job_id, previous):
                return False
            return self._send_control("speed", {"print": dict(
                sequence_id=sequence or str(time.time_ns() % 1000000000), command="print_speed", param=str(level)
            )})

    def _send_control(self, control, payload):
        """Caller holds the device lock across validation and publish."""
        now = time.monotonic()
        if now < self.switch_next.get(control, 0):
            return False
        sent = self.client.publish(f"device/{self.client.serial}/request",
                                   json.dumps(payload), qos=0, retain=False)
        if sent.rc != mqtt.MQTT_ERR_SUCCESS:
            return False
        self.switch_next[control] = now + 1
        # Ask for a fresh report on the next poll, never infer state from a send.
        if control in ("sound", "speed"):
            self.requested = 0
        return True

    def _observe_run(self, patch, stamp):
        """Keep contradictions across subscriptions, separate from session telemetry.

        Firmware can reuse a primary ID or deliver a secondary ID on its own.
        Missing keys are not reports. An explicit change to a known identifier,
        even if later reversed, rules out older studio cancellations.
        """
        known = getattr(self, "_observed_job", {})
        for field in JOB_FIELDS:
            if field not in patch:
                continue
            value = patch[field]
            if field in JOB_IDS:
                value = identifier({field: value})
            elif not isinstance(value, str) or not value:
                continue
            if field in known and known[field] != value:
                self.studio_outcome_after = stamp
            if value:
                known[field] = value
            else:
                known.pop(field, None)
        self._observed_job = known

    def receive(self, client, userdata, msg):
        # A report queued behind a preflight lock predates its pushall request.
        stamp, tick = time.time(), time.monotonic()
        try:
            patch = json.loads(msg.payload).get("print")
            if not isinstance(patch, dict) or patch.get("command") in ("print_option", "print_speed"):
                return
            if patch.get("command") == "project_file":
                # A command reply can echo the job name even when rejected.
                # Only status reports should update the active job or history.
                with self.lock:
                    receipt = getattr(self, "dispatch", None)
                    if receipt and str(patch.get("sequence_id")) == receipt["sequence"]:
                        if any(k in patch and patch[k] != v for k, v in receipt.get("expected", {}).items()):
                            return
                        result = str(patch.get("result", "")).lower()
                        if result in ("fail", "failed", "error", "invalid", "denied", "rejected"):
                            receipt["status"] = "rejected"
                        elif result in ("success", "ok") and receipt["status"] == "sent":
                            receipt["status"] = "accepted"
                return
            profile = runtime(self)
            patch = mapped_report(patch, profile)
            if not patch.keys() & (
                FIELDS
                | {
                    "gcode_state",
                    "sdcard",
                    "ams",
                    "mc_percent",
                    "nozzle_temper",
                    "bed_temper",
                    "hms",
                    "print_error",
                    "layer_num",
                    "mc_remaining_time",
                    "vir_slot",
                    "vt_tray",
                    "mc_print_line_number",
                    "ams_mapping",
                    "ams_mapping2",
                    "device",
                    "subtask_name",
                    "total_layer_num",
                    "chamber_temper",
                    "nozzle_target_temper",
                    "bed_target_temper",
                }
            ):
                # An ID alone cannot create an observation or refresh the
                # connection, but it can contradict the last terminal report.
                if not patch.keys().isdisjoint(JOB_FIELDS):
                    with self.lock:
                        self._observe_run(patch, stamp)
                return
            with self.lock:
                previous = self.data
                reset_job = (
                    patch.get("subtask_name")
                    and patch["subtask_name"] != previous.get("subtask_name")
                ) or (
                    previous.get("gcode_state")
                    in {"FINISH", "FAILED", "IDLE", "CANCELED", "CANCELLED"}
                    and patch.get("gcode_state")
                    in {"PREPARE", "RUNNING", "SLICING", "PAUSE"}
                )
                if reset_job:
                    self.job_generation += 1
                    previous = {
                        k: v
                        for k, v in previous.items()
                        if k
                        not in (
                            "stg_cur",
                            "mc_print_sub_stage",
                            "gcode_file_prepare_percent",
                            "mc_percent",
                            "mc_remaining_time",
                            "layer_num",
                            "total_layer_num",
                            "gcode_file",
                            "print_type",
                            "plate_idx",
                            "subtask_name",
                            "task_id",
                            "subtask_id",
                            "lan_task_id",
                            "print_error",
                            "hms",
                        )
                    }
                merged = previous | patch
                # Consecutive same-name runs can have different files.
                old_id, new_id = identifier(previous), identifier(merged)
                changed_job = old_id and new_id and old_id != new_id
                if changed_job:
                    self.job_generation += 1
                if changed_job or reset_job:
                    self.feeder_seen = False
                    for key in ("ams_mapping", "ams_mapping2"):
                        if key not in patch:
                            merged.pop(key, None)
                self.cancel_until = merge_diagnostics(
                    previous, patch, merged, reset_job or changed_job, self.cancel_until
                )
                for key in ("ipcam", "upgrade_state"):
                    if isinstance(patch.get(key), dict):
                        merged[key] = (previous.get(key) or {}) | patch[key]
                if "device" in patch:
                    merged["device"] = (self.data.get("device") or {}) | patch["device"]
                if "ams" in patch:
                    merged["ams"] = (self.data.get("ams") or {}) | patch["ams"]
                if "gcode_state" not in previous:
                    self.events.restore_cancel(merged, stamp)
                normalized = normalize(merged, profile, prefix=family(self.client.serial))
                was_lit = self._light_mode() == "on"
                stamps = getattr(self, "studio_observed", {})
                if ("outcome" not in stamps or reset_job or stamp <= self.updated
                        or any(self.data.get(k) != merged.get(k) for k in OUTCOME_FIELDS)):
                    stamps["outcome"] = stamp
                self._observe_run(patch, stamp)
                fault = (merged.get("gcode_state") == "FAILED"
                         and number_code(merged.get("print_error")) not in (0, CANCEL))
                if patch.get("gcode_state") in ACTIVE or fault:
                    self.studio_outcome_after = stamp
                self.data = merged
                if was_lit and self._light_mode() != "on":
                    self.photo_light_owner = None
                # A state packet cannot renew a different field's receipt.
                for field, reported in (
                        ("light", "lights_report" in patch),
                        ("sound", "cfg" in patch or ("home_flag" in patch and "cfg" not in merged)),
                        ("speed", "spd_lvl" in patch),
                        ("start", "subtask_name" in patch)):
                    if reported:
                        stamps[field], self._field_ticks[field] = stamp, tick
                    elif field in stamps and (stamp < self.updated or not fresh_sample(
                            stamps[field], self._field_ticks.get(field), 45, now=stamp)):
                        # An absent start key would fall back to state_updated.
                        stamps[field] = 0
                self.updated, self.updated_tick = stamp, tick
                self.studio_observed = stamps
                if "gcode_state" in patch:
                    self.state_updated, self.state_tick = stamp, tick
                self.reports.update(
                    self.info["id"],
                    patch,
                    merged,
                    normalized["materials"],
                    self.updated,
                    model=profile,
                )
                feed = None
                if normalized["state"] == "RUNNING":
                    try:
                        dual = supports(profile, "dual")
                        fresh = ("extruder" in (patch.get("device") or {}) if dual
                                 else "tray_now" in (patch.get("ams") or {}))
                        if fresh:
                            self.feeder_seen = True
                        if getattr(self, "feeder_seen", False) and (fresh or
                                patch.keys() & {"ams", "vir_slot", "vt_tray", "ams_mapping", "ams_mapping2"}):
                            feed = feed_tracker.observation(normalized["materials"], self.reports,
                                                            patch if fresh else merged, merged, dual)
                    except (ValueError, KeyError, AttributeError, TypeError, OverflowError):
                        # Unusable optional fields must not suppress print history.
                        pass
                self.events.put(self.info, normalized, merged, self.updated, track=True, feed=feed,
                                line=patch.get("mc_print_line_number"))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return

    def snapshot(self):
        with self.lock:
            now = time.time()
            if self.connected and not fresh_sample(self.requested, self.requested_tick, 30, now=now):
                self.refresh()
            fresh = (
                self.connected
                and fresh_telemetry(self, now=now)
                and "gcode_state" in self.data
            )
            return (
                self.info
                | normalize(self.data if fresh else {}, runtime(self), prefix=family(self.client.serial))
                | dict(
                    camera=getattr(getattr(self, "camera", None), "available", None),
                    online=fresh,
                    updated=self.updated or None,
                    connection=(
                        "live" if fresh else "stale" if self.connected else "offline"
                    ),
                )
            )
