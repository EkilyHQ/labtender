import { address, route, deviceUrl } from "./mesh";
import type { PauseReason, QueueItem } from "./devices";

export type TaskTarget = { device: string; task: string } & (
  | { kind: "queue"; entry: number; taskId?: string; physical?: string }
  | { kind: "record"; record: number; live?: boolean; jobId?: string }
);
export type Entry = {
  estimatedCost?: string;
  id: number;
  device: string;
  printer: string;
  task: string;
  calibration?: boolean;
  format?: string;
  state: string;
  open: boolean;
  archived?: boolean;
  first: number;
  seen: number;
  ended: number | null;
  layer: number | null;
  layers: number | null;
  progress: number | null;
  errors: string[];
  lastPause?: {
    reason: PauseReason | null;
    code: string | null;
    layer: number | null;
    at: number;
  };
  slice?: { filename: string; plate: number; grams?: number; seconds?: number };
};

export const archiveUrl = (id: number, device = "") =>
  route(device, "/api/v1/print-history/" + id + "/archive");
const titles: Record<string, string> = {
  SLICING: "切片中",
  PREPARE: "准备中",
  RUNNING: "打印中",
  PAUSE: "已暂停",
  FINISH: "已完成",
  FAILED: "失败",
  CANCELED: "已取消",
  CANCELLED: "已取消",
  OFFLINE: "待确认",
  UNKNOWN: "结果未知",
};
const fmt = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
export const date = (n: number) => fmt.format(n * 1000);

export const title = (r: Entry) =>
  r.calibration ? "自动校准" : r.task || "未命名任务";
export const outcome = (r: Entry) =>
  (r.calibration && r.state === "RUNNING"
    ? "校准中"
    : titles[r.state] || "未知") +
  (r.progress == null ? "" : " · " + r.progress + "%");

export function taskAsset(taskId?: string) {
  return taskId && /^[a-f0-9]{64}$/.test(taskId)
    ? "/manage/studio/tasks/" + taskId : undefined;
}

export function queueUrl(
  device: string,
  item: Pick<QueueItem, "id" | "record">,
) {
  return item.record != null
    ? archiveUrl(item.record, device)
    : deviceUrl(device) + "/queue/" + item.id;
}

export function jobDownload(device: string, jobId: string) {
  const { base, id } = address(device);
  return (
    base +
    "/manage/files/job/" +
    encodeURIComponent(id) +
    "/" +
    encodeURIComponent(jobId) +
    "/download"
  );
}
export function queueDownload(
  device: string,
  entry: number,
  record?: number | null,
) {
  if (record != null) return archiveUrl(record, device) + "/download";
  const { base, id } = address(device);
  return (
    base +
    "/manage/files/queue/" +
    encodeURIComponent(id) +
    "/" +
    entry +
    "/download"
  );
}
