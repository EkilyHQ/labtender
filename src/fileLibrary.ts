import { colorName, type FilamentColor } from "./filamentColors";
import {
  archiveUrl,
  queueUrl,
  queueDownload,
  taskAsset,
  type TaskTarget,
} from "./taskDetails";
import type { Bed } from "./plateView";

export type PreviewInfo = {
  slice?: SliceInfo;
  bedType?: string;
  printerModel?: string;
  bedBounds?: Bed;
  sha256?: string;
  pathVersion?: number;
  cachedOnly?: boolean;
  filename: string;
  plate: number;
  size: number;
  cover?: boolean;
  top: boolean;
  paths: boolean;
  pauseLayers?: number[];
  grams?: number;
  seconds?: number;
  filaments?: {
    id?: number;
    type: string;
    grams: number;
    color?: string | null;
  }[];
};

type Base = {
  physical?: string;
  device: string;
  printer: string;
  nativePrinter?: string;
  filename: string;
  at: number | null;
  source?: "mcp" | "web";
  original?: string;
};
export type StoredUse = Base & { plate: number; task: string } & (
    | { kind: "archive"; record: number; open: boolean }
    | { kind: "queue"; record: number | null; entry: number; position: number; taskId?: string }
  );
export type CachedUse = Base & { kind: "cached"; plate: number };
export type FileUse =
  | CachedUse
  | StoredUse
  | (Base & {
      kind: "staged";
      downloadable?: boolean;
      expires: number;
      plates: number[];
    });
export type NozzleSpec = {
  number?: number;
  diameter?: number;
  material?: string;
};
export type SliceFilament = FilamentColor & {
  id: number;
  type?: string;
  profile?: string;
  materialName?: string;
  projectType?: string;
  nozzle?: number;
  object?: boolean;
  support?: boolean;
  diameter?: number;
  grams?: number;
  meters?: number;
  nozzleTemperature?: number;
  firstNozzleTemperature?: number;
  bedTemperature?: number;
  firstBedTemperature?: number;
};
export type SliceInfo = {
  model?: string;
  bed?: string;
  nozzles?: NozzleSpec[];
  filaments?: SliceFilament[];
  grams?: number;
  seconds?: number;
  layerHeight?: number;
  firstLayerHeight?: number;
  height?: number;
  layers?: number;
  walls?: number;
  topLayers?: number;
  bottomLayers?: number;
  density?: number;
  infill?: string;
  support?: boolean;
  primeTower?: boolean;
  brim?: string;
  printProfile?: string;
};
export type PrintFile = {
  sha256: string;
  size: number;
  uses: FileUse[];
  cachedOriginal?: boolean;
  snapshotOnly?: boolean;
  snapshotAt?: number;
  project?: boolean;
  attachment?: boolean;
  backup?: { hosts: string[]; pending: number };
  durable?: boolean;
  mesh?: Record<number, boolean>;
  meshPending?: boolean;
  cachedParts?: Record<number, string[]>;
  slices?: Record<number, SliceInfo>;
};

// One open library in one document. A permission change drops this object.
export type LibrarySession = {
  scope: string;
  query: string;
  titles?: string[];
};

// Mesh outputs live only as long as the file drawer. They must not appear
// in the archive, upload pool or persistent browser path cache.
export type ReslicePreview = { info: PreviewInfo; motion: Blob; image?: never };
export type ResliceSource = {
  sha256: string;
  name: string;
  plate: number;
  slice?: SliceInfo;
};
export type SlicedFile = { file: File; sha: string; plate: number };
export function meshLabel(file: PrintFile, n: number) {
  const status = file.mesh?.[n];
  return status === true
    ? "有网格"
    : status === false
      ? "无网格"
      : file.meshPending
        ? "检测中"
        : "未检测";
}
export const materialTitle = (f: SliceFilament) =>
  [
    colorName(f),
    f.materialName || f.type,
    f.nozzle ? "喷嘴 " + f.nozzle : null,
    f.grams != null ? f.grams + " g" : null,
  ]
    .filter(Boolean)
    .join(" · ");
export function temperature(label: string, normal?: number, first?: number) {
  if (first != null && first !== normal)
    return (
      label +
      "首层 " +
      first +
      "°C" +
      (normal != null ? "，其余 " + normal + "°C" : "")
    );
  return normal != null ? (label ? label + " " : "") + normal + "°C" : "";
}
export function nozzleTitle(n: NozzleSpec) {
  return [n.diameter != null ? n.diameter + " mm" : null, n.material]
    .filter(Boolean)
    .join(" · ");
}
export function nozzleSummary(nozzles: NozzleSpec[] = []) {
  if (!nozzles.length) return "";
  const first = nozzles[0];
  if (nozzles.length === 1) return nozzleTitle(first);
  if (
    nozzles.every(
      (n) => n.diameter === first.diameter && n.material === first.material,
    )
  ) {
    return [
      first.diameter ? first.diameter + " mm × " + nozzles.length : null,
      first.material,
    ]
      .filter(Boolean)
      .join(" · ");
  }
  return nozzles.map((n) => nozzleTitle(n) || "未知").join(" / ");
}
export const plateNumbers = (u: FileUse) =>
  u.kind === "staged" ? u.plates : [u.plate];
export function findPlate(
  file: PrintFile,
  use: FileUse,
  query: string,
  mesh = "",
) {
  const search = query.trim().toLowerCase();
  const plates = plateNumbers(use).filter((n) => matchesMesh(file, n, mesh));
  if (search)
    for (const n of plates) {
      const s = file.slices?.[n];
      if (
        s &&
        [
          s.model,
          s.bed,
          s.printProfile,
          nozzleSummary(s.nozzles),
          ...(s.filaments?.flatMap((f) => [
            f.type,
            f.profile,
            f.materialName,
            f.colorName,
            f.colorNumber,
            f.color && "#" + f.color,
          ]) ?? []),
        ]
          .join(" ")
          .toLowerCase()
          .includes(search)
      )
        return n;
    }
  return undefined;
}
export const filters = [
  ["", "全部"],
  ["queue", "排队中"],
] as const;
export const filename = (u: FileUse) => u.original || u.filename;
// Preserve the full owner-qualified identifier for file and task requests.
// Older retained directories only carried the qualified display name.
export function printerLabel(u: FileUse) {
  if (u.nativePrinter) return u.nativePrinter;
  if (!u.device.startsWith("@")) return u.printer;
  const end = u.printer.lastIndexOf(" · ");
  if (end > 0) return u.printer.slice(0, end);
  return u.kind === "cached" ? "工作室文件" : u.printer;
}
export const label = (u: FileUse) =>
  u.kind === "cached"
    ? u.source === "web"
      ? "网页上传"
      : u.source === "mcp"
        ? "MCP 上传"
        : "工作室文件"
    : u.source === "mcp"
      ? "MCP 上传"
      : u.source === "web"
        ? "网页上传"
        : u.kind === "archive"
          ? "任务归档"
          : u.kind === "staged"
            ? "暂存中"
            : u.record != null
              ? "历史重打"
              : "排队上传";
export function bytes(n: number) {
  if (n >= 1024 ** 3) return +(n / 1024 ** 3).toFixed(2) + " GB";
  if (n < 1024) return n + " B";
  if (n < 1024 ** 2) return +(n / 1024).toFixed(1) + " KB";
  return +(n / 1024 ** 2).toFixed(2) + " MB";
}
export const isStored = (u: FileUse): u is StoredUse =>
  u.kind === "archive" || u.kind === "queue";
export const libraryUrl = (sha: string, plate: number) =>
  "/manage/files/library/" + sha + "/" + plate;
export function stagedPreview(
  file: PrintFile,
  plate: number,
): CachedUse | undefined {
  const use = file.uses.find(
    (u) => u.kind === "staged" && u.downloadable && u.plates.includes(plate),
  );
  if (use) return { ...use, kind: "cached", plate };
}
export const preview = (file: PrintFile, u: StoredUse | CachedUse) =>
  u.kind === "cached" || u.device.startsWith("@")
    ? libraryUrl(file.sha256, u.plate)
    : u.kind === "archive"
      ? archiveUrl(u.record, u.device)
      : taskAsset(u.taskId) ?? queueUrl(u.device, { id: u.entry, record: u.record });
// An archive is permanent. Prefer it even if the same bytes are queued or staged.
export function fileDownload(file: PrintFile, use: FileUse, manage: boolean) {
  if (
    manage &&
    (use.device.startsWith("@") || use.kind === "cached" || file.cachedOriginal)
  ) {
    if (!file.cachedOriginal && file.uses.every((u) => u.kind === "cached"))
      return;
    return libraryUrl(file.sha256, plateNumbers(use)[0]) + "/download";
  }
  const archived = file.uses.filter((u) => u.kind === "archive");
  const copy = archived.find((u) => u.device === use.device) ?? archived[0];
  if (copy) return archiveUrl(copy.record, copy.device) + "/download";
  if (!manage) return;
  const queues = file.uses.filter((u) => u.kind === "queue");
  const queue = queues.find((u) => u.device === use.device) ?? queues[0];
  if (queue) {
    const task = !queue.device.startsWith("@") && taskAsset(queue.taskId);
    return task ? task + "/download" : queueDownload(queue.device, queue.entry, queue.record);
  }
  if (
    use.kind === "staged" &&
    use.downloadable &&
    /^[a-f0-9]{64}$/.test(file.sha256)
  )
    return "/manage/files/staged/" + file.sha256 + "/download";
}
export function target(u: StoredUse): TaskTarget {
  const { device, task } = u;
  return u.kind === "queue"
    ? { kind: "queue", device, task, entry: u.entry, taskId: u.taskId, physical: u.physical }
    : { kind: "record", device, task, record: u.record };
}
export function matchesMesh(f: PrintFile, n: number, filter: string) {
  if (!filter) return true;
  if (f.attachment) return false;
  const status = f.mesh?.[n];
  return filter === "unknown"
    ? typeof status !== "boolean"
    : status === (filter === "yes");
}
export function matches(
  f: PrintFile,
  filter: string,
  device: string | ReadonlySet<string>,
  query: string,
  mesh = "",
  source = "",
) {
  const search = query.trim().toLowerCase();
  return f.uses.find(
    (u) =>
      (!filter || filter === u.kind) &&
      (!source || source === u.source) &&
      plateNumbers(u).some((n) => matchesMesh(f, n, mesh)) &&
      (!device ||
        (typeof device === "string"
          ? device === u.device
          : device.has(u.device))) &&
      (!search ||
        [
          u.filename,
          u.original,
          u.device,
          printerLabel(u),
          label(u),
          isStored(u) ? u.task : "",
          f.sha256,
        ]
          .join(" ")
          .toLowerCase()
          .includes(search) ||
        findPlate(f, u, search, mesh) != null),
  );
}
export function backupLabel(f: PrintFile) {
  const b = f.backup;
  if (!b) return "异地副本待核实";
  return (
    (b.hosts.length || !b.pending
      ? "异地副本 " + b.hosts.length + " 份"
      : "异地副本") + (b.pending ? " · " + b.pending + " 台待核实" : "")
  );
}
