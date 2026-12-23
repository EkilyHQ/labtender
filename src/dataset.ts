import { AccessChanged } from "./viewCache";
export type BedLabel = "pending" | "clear" | "occupied" | "uncertain";
export type Action =
  | Exclude<BedLabel, "pending">
  | "trash"
  | "restore"
  | "purge"
  | "include"
  | "exclude";
export type Backup =
  | "verified"
  | "pending"
  | "unsupported"
  | "offline"
  | "syncing"
  | "error"
  | "space"
  | "damaged";
export type PhotoEntry = {
  id: string;
  revision: number;
  device: string;
  printer: string;
  captured: number;
  source: string;
  origin: string;
  plate?: number;
  bed?: string;
  label: BedLabel;
  labeled?: number;
  shared: boolean;
  excluded: boolean;
  trashed: number;
  history: { label: BedLabel; actor: string; at: number }[];
  task: { record?: number; entry?: number; sha256?: string; name?: string };
};
export type Source = {
  node: string;
  name: string;
  place: string;
  online: boolean;
  local: boolean;
  writable: boolean;
  studio?: boolean;
  placeholder?: boolean;
  lastSync?: number;
  replica?: boolean;
  items: PhotoEntry[];
  status?: Backup | "live";
  backup?: Backup;
  purged?: number;
  copies?: {
    node: string;
    name: string;
    place?: string;
    status: Backup;
    different: boolean;
    online: boolean;
    lastSync?: number;
  }[];
};
export type DatasetRow = PhotoEntry & { key: string; host: Source };

// These are authenticated POST reads. Keep their bodies off the persistent
// cache and leave room in the browser's connection pool for the status stream,
// full-size viewer and explicit edits. One distant host can use only one slot.
const thumbnails = new Set<() => void>();
const remote = new Set<string>();
let activeThumbnails = 0;
export async function thumbnail(row: DatasetRow, signal: AbortSignal) {
  const host = row.host.local || row.host.replica ? "" : row.host.node;
  await new Promise<void>((resolve, reject) => {
    signal.throwIfAborted();
    function cancel() {
      thumbnails.delete(start);
      reject(signal.reason);
    }
    function start() {
      if (activeThumbnails >= 2 || (host && remote.has(host))) return;
      thumbnails.delete(start);
      signal.removeEventListener("abort", cancel);
      activeThumbnails++;
      if (host) remote.add(host);
      resolve();
    }
    signal.addEventListener("abort", cancel, { once: true });
    thumbnails.add(start);
    start();
  });
  try {
    signal.throwIfAborted();
    const response = await post(
      "thumb",
      { node: row.host.node, id: row.id },
      signal,
    );
    return await response.blob();
  } finally {
    activeThumbnails--;
    if (host) remote.delete(host);
    thumbnails.forEach((start) => start());
  }
}
export const photoLabels = {
  clear: "安全",
  occupied: "危险",
  uncertain: "看不清",
} as const;
export const labels: Record<BedLabel, string> = {
  pending: "待标注",
  ...photoLabels,
};
export const phases: Record<Backup, string> = {
  verified: "已验证恢复点",
  pending: "等待同步",
  offline: "主机离线",
  syncing: "同步中",
  unsupported: "旧版不支持",
  error: "同步未完成",
  space: "空间不足",
  damaged: "副本校验异常",
};
export const origins: Record<string, string> = {
  upload: "新建任务",
  history: "历史重打",
  queue: "队首任务",
  manual: "手动采集",
  printing: "打印中",
  ended: "结束后 15 秒",
  after3: "结束后 3 分钟",
  after15: "结束后 15 分钟",
};
const formatter = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
export const date = (time: number) => formatter.format(time * 1000);
export const identity = (item: DatasetRow) => ({
  id: item.id,
  revision: item.revision,
});
export async function post(
  action: string,
  body: object,
  signal: AbortSignal,
  view?: "first" | "progress",
) {
  const res = await fetch("/manage/dataset/" + action, {
    method: "POST",
    signal: AbortSignal.any([
      signal,
      AbortSignal.timeout(action === "export" ? 180000 : 20000),
    ]),
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      "X-Labtender": "manage",
      ...(action === "list" && view ? { "X-Lab-View": view } : {}),
    },
    body: JSON.stringify(body),
  });
  if ([401, 403].includes(res.status))
    throw new AccessChanged("当前连接无权访问数据集");
  if (!res.ok)
    throw Error(
      (await res.json().catch(() => null))?.detail || "暂时无法访问数据集",
    );
  return res;
}
export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

export function listing(sources: Source[]) {
  return sources.map((s) => ({
    node: s.node,
    name: s.name,
    place: s.place,
    local: s.local,
    online: false,
    writable: false,
    placeholder: true,
    items: s.items.map(
      ({
        id,
        device,
        printer,
        captured,
        label,
        shared,
        excluded,
        trashed,
      }) => ({
        id,
        device,
        printer,
        captured,
        label,
        shared,
        excluded,
        trashed,
      }),
    ),
  }));
}
export function photoRows(
  sources: Source[],
  trash = false,
  studio = true,
): DatasetRow[] {
  return sources
    .flatMap((host) =>
      host.items.map((r) => ({ ...r, key: host.node + "-" + r.id, host })),
    )
    .filter((r) =>
      trash ? !!r.trashed : !r.trashed && (!studio || !r.excluded),
    )
    .sort((a, b) => (trash ? b.trashed - a.trashed : b.captured - a.captured));
}
