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
  enabled.value = set;
  try {
    localStorage.setItem(key, JSON.stringify([...set]));
  } catch {
    /* Session only. */
  }
  void unlock();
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
export function observeAlerts(devices: Device[]) {
  for (const d of devices) {
    if (d.kind !== "3d" || !d.online || d.calibration) continue;
    const prior = states.get(d.id);
    states.set(d.id, d.state);
    if (!enabled.value.has(d.id) || !prior || prior === d.state) continue;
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
