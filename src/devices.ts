import { updatedAt } from "./studioHealth";
import { deviceUrl } from "./mesh";
import type { Reading } from "./templates";
import type { Readings } from "./PrinterReadings.vue";
type Tray = {
  cachedRemaining?: number;
  nozzle?: number;
  materialName?: string;
  colorName?: string;
  status: string;
  label: string;
  type: string | null;
  color: string | null;
  remaining: number | null;
  active: boolean;
};
export type PauseReason = "gcode" | "manual" | "requested";
export const pauseLabel = (reason?: PauseReason | null) =>
  reason === "gcode"
    ? "G-code 暂停"
    : reason === "manual"
      ? "手动暂停"
      : "已暂停";
export type QueueItem = {
  id: number;
  taskId?: string;
  studioAsset?: boolean;
  sourceDevice?: string;
  sourceEntry?: number;
  record: number | null;
  task: string;
  seconds: number | null;
  plate: number;
  review?: boolean;
};
export type PrintQueue = {
  planId?: string;
  generation?: string;
  revision: number;
  items: QueueItem[];
  readOnly?: boolean;
  provisional?: boolean;
  incomplete?: boolean;
  needsOrder?: boolean;
  snapshotAt?: number;
  owner?: string;
};
export type Device = {
  entityId?: string;
  studioPhysical?: string;
  studioHistory?: boolean;
  studioPlan?: boolean;
  studioPending?: "claimed" | "uncertain" | null;
  alternateOf?: string;
  connections?: {
    id: string;
    host: string;
    local: boolean;
    online: boolean;
    waiting: number | null;
  }[];
  meshNode?: string;
  meshHost?: string;
  nativeName?: string;
  meshOnline?: boolean;
  meshVia?: string;
  meshQuality?: {age:number; delay:number; gaps:number; slow:boolean; reconnecting:boolean};
  lastState?: string;
  telemetryOnly?: boolean;
  printQueue?: PrintQueue;
  queueError?: boolean;
  pauseReason?: PauseReason;
  statusCode?: string;
  readings?: Readings;
  camera?: boolean | null;
  jobId?: string;
  nextPause?: { layer: number; minutes: number | null };
  canReprint?: boolean;
  kind?: string;
  templateId: string;
  templateName: string;
  panels: string[];
  cameraStream?: "mjpeg" | "fmp4";
  openFrame?: boolean;
  remainingSupported?: boolean;
  manualExternal?: boolean;
  categoryId?: string;
  categoryLabel?: string;
  interval?: number;
  metrics?: Reading[];
  accepting?: boolean;
  queue?: number;
  jobsError?: boolean;
  photoJobs?: { task: string; state: string; format: string }[];
  ribbon?: number;
  media?: string;
  resolution?: string;
  message?: string;
  model: string;
  id: string;
  name: string;
  state: string;
  online: boolean;
  connection: string;
  updated: number | null;
  task: string | null;
  calibration?: boolean;
  progress: number | null;
  minutes: number | null;
  layer: number | null;
  layers: number | null;
  errors: string[];
  materials: Tray[];
  temperatures: Record<string, (number | null)[]>;
};
const labels: Record<string, string> = {
  ONLINE: "在线",
  STOPPED: "已停止",
  IDLE: "空闲",
  RUNNING: "打印中",
  PREPARE: "准备中",
  PAUSE: "已暂停",
  CANCELLED: "已取消",
  CANCELED: "已取消",
  FINISH: "已完成",
  FAILED: "打印失败",
  SLICING: "切片中",
};
export const temp: Record<string, string> = {
  tool0: "喷嘴 1",
  tool1: "喷嘴 2",
  bed: "热床",
  nozzle: "喷嘴",
  chamber: "腔体",
};
const calibrationLabels: Record<string, string> = {
  RUNNING: "校准中",
  FINISH: "校准完成",
  FAILED: "校准失败",
};
// A missing telemetry sample does not establish a fault on the machine.
export const staleDevice = (p: Device) =>
  !p.online && (p.meshOnline === false || p.connection === "stale");
export function freshness(p: Device) {
  const age = p.meshQuality?.age;
  if (!staleDevice(p) && (age == null || age < 10)) return "";
  return updatedAt(p.updated || (age != null ? Date.now() / 1000 - age : null));
}
export const status = (p: Device) =>
  p.online
    ? p.kind === "photo" && p.state === "IDLE"
        ? p.accepting
          ? "就绪"
          : "空闲"
        : p.state === "PAUSE"
          ? pauseLabel(p.pauseReason)
          : (p.calibration && calibrationLabels[p.state]) ||
            labels[p.state] ||
            p.state
    : p.telemetryOnly && p.lastState ? (labels[p.lastState] ?? "状态") + " · 只读"
      : staleDevice(p) ? "待更新" : "离线";
export function lastSnapshot(p: Device) {
  if (!p.lastState || !labels[p.lastState]) return "";
  const progress = ["RUNNING", "PAUSE"].includes(p.lastState) && p.progress != null;
  if (p.telemetryOnly) return progress ? "进度 " + p.progress + "%" : "仅可查看状态";
  return "上次状态 · " + labels[p.lastState] + (progress ? " " + p.progress + "%" : "");
}
export const jobUrl = (p: Device) => deviceUrl(p.id) + "/job/" + p.jobId;
export const active = (p: Device) =>
  ["RUNNING", "PREPARE", "PAUSE", "SLICING"].includes(p.state);
export function speed(p: Device) {
  const value = p.readings?.speed;
  if (!value || !active(p)) return "";
  return [value.mode, value.percent != null ? value.percent + "%" : null]
    .filter(Boolean)
    .join(" ");
}
// Only the camera storage notice is advisory. Unknown HMS codes stay faults.
export const cameraWarning = (message: string) =>
  /(?:^| · )HMS 05000100-00030007$/.test(message);
export const hasFaultMessage = (p: Device) =>
  p.errors.some((message) => p.kind !== "3d" || !cameraWarning(message));
// The status badge already states the outcome. Keep concrete causes and HMS alerts.
export const deviceMessages = (p: Device) =>
  p.kind === "3d" && p.state === "FAILED"
    ? p.errors.filter((message) => message !== "打印失败，请检查打印机")
    : p.errors;
export const neutral = (p: Device) =>
  p.online &&
  !hasFaultMessage(p) &&
  (!!p.pauseReason || p.state === "CANCELLED" || p.state === "CANCELED");
export const issue = (p: Device) =>
  (p.telemetryOnly && ["FAILED", "STOPPED", "PAUSE"].includes(p.lastState ?? "")) ||
  (!p.online && !staleDevice(p)) ||
  p.accepting === false ||
  p.state === "STOPPED" ||
  (p.state === "PAUSE" && !p.pauseReason) ||
  hasFaultMessage(p) ||
  p.state === "FAILED";
export const time = (n: number | null) =>
  n
    ? new Date(n * 1000).toLocaleTimeString("zh-CN", { hour12: false })
    : "暂无";
export const duration = (m: number | null) =>
  m == null
    ? "—"
    : (m >= 60 ? Math.floor(m / 60) + " 小时 " : "") + (m % 60) + " 分钟";
export function pauseEta(d: Device) {
  const p = d.nextPause;
  if (!p || !d.online || !["RUNNING", "PREPARE"].includes(d.state)) return "";
  const layer = "第 " + p.layer + " 层";
  return p.minutes == null
    ? "下次暂停 · " + layer
    : "距暂停 " +
        (p.minutes < 1
          ? "不足 1 分钟"
          : "约 " + duration(Math.round(p.minutes))) +
        " · " +
        layer;
}
export const trayText: Record<string, string> = {
  empty: "空槽",
  unknown: "未识别",
  reading: "读取中",
  loaded: "已装料",
};
export const temps = (d: Device) =>
  Object.entries(d.temperatures).filter(
    ([k]) =>
      k !== "nozzle" ||
      !("tool0" in d.temperatures && "tool1" in d.temperatures),
  );

/** Keep the same state colours in navigation, summaries and detail views. */
export function deviceTone(p: Device) {
  if (staleDevice(p)) return "neutral";
  if (!p.online) return "offline";
  if (issue(p)) return "fault";
  if (neutral(p)) return "neutral";
  if (active(p)) return "printing";
  return "ready";
}
export const media = (p: Device) =>
  p.media === "na_index-4x6_4x6in"
    ? "4 × 6 英寸"
    : p.media === "oe_photo_3x3in"
      ? "3 × 3 英寸"
      : p.media || "未知";
export const ribbon = (p: Device) =>
  p.ribbon == null ? "未知" : p.ribbon + "%";
