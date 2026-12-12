import type { Reading } from "./templates";
import type { Readings } from "./PrinterReadings.vue";
type Tray = {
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
export type Device = {
  pauseReason?: PauseReason;
  statusCode?: string;
  readings?: Readings;
  camera?: boolean | null;
  jobId?: string;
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
export const status = (p: Device) =>
  p.online
    ? p.kind === "cnc"
      ? p.state === "Idle"
        ? "空闲"
        : p.state
      : p.kind === "photo" && p.state === "IDLE"
        ? p.accepting
          ? "就绪"
          : "空闲"
        : p.state === "PAUSE"
          ? pauseLabel(p.pauseReason)
          : labels[p.state] || p.state
    : p.connection === "stale"
      ? "数据过期"
      : "离线";
export const jobUrl = (p: Device) =>
  "/api/v1/devices/" + encodeURIComponent(p.id) + "/job/" + p.jobId;
export const active = (p: Device) =>
  ["RUNNING", "PREPARE", "PAUSE", "SLICING"].includes(p.state);
export function speed(p: Device) {
  const value = p.readings?.speed;
  if (!value || !active(p)) return "";
  return [value.mode, value.percent != null ? value.percent + "%" : null]
    .filter(Boolean)
    .join(" ");
}
// The status badge already states the outcome. Keep concrete causes and HMS alerts.
export const deviceMessages = (p: Device) =>
  p.kind === "3d" && p.state === "FAILED"
    ? p.errors.filter((message) => message !== "打印失败，请检查打印机")
    : p.errors;
export const neutral = (p: Device) =>
  p.online &&
  !p.errors.length &&
  (!!p.pauseReason || p.state === "CANCELLED" || p.state === "CANCELED");
export const issue = (p: Device) =>
  !p.online ||
  p.accepting === false ||
  p.state === "STOPPED" ||
  (p.state === "PAUSE" && !p.pauseReason) ||
  p.errors.length ||
  p.state === "FAILED";
export const time = (n: number | null) =>
  n
    ? new Date(n * 1000).toLocaleTimeString("zh-CN", { hour12: false })
    : "暂无";
export const duration = (m: number | null) =>
  m == null
    ? "—"
    : (m >= 60 ? Math.floor(m / 60) + " 小时 " : "") + (m % 60) + " 分钟";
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
  if (!p.online) return "offline";
  if (issue(p)) return "fault";
  if (neutral(p)) return "neutral";
  if (active(p)) return "printing";
  return "ready";
}
export const media = (p: Device) =>
  p.media === "na_index-4x6_4x6in" ? "4 × 6 英寸" : p.media || "未知";
export const ribbon = (p: Device) =>
  p.ribbon == null ? "未知" : p.ribbon + "%";
