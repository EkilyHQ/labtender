import { ref } from "vue";
import type { Device } from "./devices";

const key = "labtender.browserAudio.v1";
function read() {
  try {
    const ids = JSON.parse(localStorage.getItem(key) || "[]");
    return new Set<string>(Array.isArray(ids) ? ids : []);
  } catch {
    return new Set<string>();
  }
}
export const enabled = ref(read());
let audio: AudioContext | undefined;
export const blocked = ref(false);
async function unlock() {
  if (!enabled.value.size) return;
  try {
    audio ??= new AudioContext();
    if (audio.state !== "running") await audio.resume();
    blocked.value = audio.state !== "running";
  } catch {
    blocked.value = true;
  }
}
for (const event of ["click", "keydown"])
  window.addEventListener(
    event,
    () => {
      if (audio?.state !== "running") void unlock();
    },
    { capture: true },
  );
window.addEventListener("storage", (e) => {
  if (e.key === key) enabled.value = read();
});
export function toggle(id: string) {
  const set = new Set(enabled.value);
  if (set.has(id)) set.delete(id);
  else set.add(id);
  remember(set);
  void unlock();
}
function remember(set: Set<string>) {
  enabled.value = set;
  try {
    localStorage.setItem(key, JSON.stringify([...set]));
  } catch {
    /* Session only. */
  }
}
function play(finished: boolean) {
  const ctx = audio;
  if (!ctx || ctx.state !== "running") {
    blocked.value = true;
    return;
  }
  const notes = finished ? [523, 659, 784] : [784, 523];
  for (const [i, hz] of notes.entries()) {
    const osc = ctx.createOscillator(),
      gain = ctx.createGain();
    const t = ctx.currentTime + i * 0.24;
    osc.frequency.value = hz;
    gain.gain.setValueAtTime(0, t);
    gain.gain.linearRampToValueAtTime(0.15, t + 0.018);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.42);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.43);
  }
}
const states = new Map<string, string>();
export const alertKey = (d: Device) => d.entityId ?? d.studioPhysical ?? d.id;
export function resetAlerts() {
  states.clear();
}
export function observeAlerts(devices: Device[]) {
  // Move a previous per-connection preference once, without playing a
  // transition for an alias first observed after an upgrade or a reconnect.
  const saved = new Set(enabled.value);
  for (const d of devices) {
    if (d.kind !== "3d" || !d.entityId) continue;
    if (saved.delete(d.id)) saved.add(d.entityId);
  }
  if ([...enabled.value].some(id => !saved.has(id))) remember(saved);
  for (const d of devices) {
    if (d.kind !== "3d" || d.alternateOf || !d.online || d.calibration ||
        d.meshOnline === false || d.connection === "stale" || (d.meshQuality?.age ?? 0) >= 10) continue;
    const key = alertKey(d);
    const prior = states.get(key);
    states.set(key, d.state);
    if (!enabled.value.has(key) || !prior || prior === d.state) continue;
    if (
      d.state === "PAUSE" ||
      (d.state === "FINISH" && ["RUNNING", "PREPARE", "PAUSE"].includes(prior))
    ) {
      try {
        play(d.state === "FINISH");
      } catch {
        blocked.value = true;
      }
    }
  }
}
