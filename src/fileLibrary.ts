import { colorName, type FilamentColor } from "./filamentColors";
import { archiveUrl, queueUrl, type TaskTarget } from "./taskDetails";

type Base = {
  device: string;
  printer: string;
  filename: string;
  at: number | null;
  source?: "mcp" | "web";
  original?: string;
};
export type StoredUse = Base & { plate: number; task: string } & (
    | { kind: "archive"; record: number; open: boolean }
    | { kind: "queue"; record: number | null; entry: number; position: number }
  );
export type FileUse =
  StoredUse | (Base & { kind: "staged"; expires: number; plates: number[] });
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
  slices?: Record<number, SliceInfo>;
};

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
export function findPlate(file: PrintFile, use: FileUse, query: string) {
  const search = query.trim().toLowerCase();
  const plates = plateNumbers(use);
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
  ["archive", "任务归档"],
  ["queue", "排队中"],
  ["mcp", "MCP 上传"],
] as const;
export const filename = (u: FileUse) => u.original || u.filename;
export const label = (u: FileUse) =>
  u.source === "mcp"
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
  if (n < 1024) return n + " B";
  if (n < 1024 ** 2) return +(n / 1024).toFixed(1) + " KB";
  return +(n / 1024 ** 2).toFixed(2) + " MB";
}
export const isStored = (u: FileUse): u is StoredUse => u.kind !== "staged";
export const preview = (u: StoredUse) =>
  u.kind === "archive"
    ? archiveUrl(u.record)
    : queueUrl(u.device, { id: u.entry, record: u.record });
export function target(u: StoredUse): TaskTarget {
  const { device, task } = u;
  return u.kind === "queue"
    ? { kind: "queue", device, task, entry: u.entry }
    : { kind: "record", device, task, record: u.record };
}
export function matches(
  f: PrintFile,
  filter: string,
  device: string,
  query: string,
) {
  const search = query.trim().toLowerCase();
  return f.uses.find(
    (u) =>
      (!filter || filter === u.kind || filter === u.source) &&
      (!device || device === u.device) &&
      (!search ||
        [
          u.filename,
          u.original,
          u.device,
          u.printer,
          label(u),
          u.kind !== "staged" ? u.task : "",
          f.sha256,
        ]
          .join(" ")
          .toLowerCase()
          .includes(search) ||
        findPlate(f, u, search) != null),
  );
}
