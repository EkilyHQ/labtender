import { Box, Images, Activity } from "@lucide/vue";

export type OptionValue = string | number | boolean;
export type OptionField = {
  key: string;
  label: string;
  type: "select" | "text" | "number";
  default: OptionValue;
  min?: number;
  max?: number;
  choices?: { value: OptionValue; label: string }[];
  when?: [string, OptionValue] | null;
};
export type Protocol = {
  id: string;
  name: string;
  kind: string;
  protocol: string;
  help: string;
  inputs: string[];
  panels: string[];
  sections: { label: string; fields: OptionField[] }[];
  bindings: { key: string; label: string; default: string }[];
  rules: [string, string][];
};
export type Metric = { label: string; path: string; unit: string };
export type Reading = Omit<Metric, "path"> & {
  value: string | number | boolean | null;
};
export type DiscoveryRule =
  | { method: "bambu" | "ipp"; models: string[] }
  | { method: "mdns"; service: string; namePrefix: string };
export type Discovered = {
  discoveryToken?: string;
  host: string;
  serial?: string;
  port?: number;
  templates: string[];
  driver: string;
  name?: string;
  model?: string;
};
type UpdateStatus = {
  revision: number;
  checked?: number;
  checking: boolean;
  error: string;
};
export type StudioSource = UpdateStatus & {
  id: string;
  name: string;
  count: number;
  url?: string;
  peer?: string;
};
export type UpdateState = UpdateStatus & {
  automatic: boolean;
  sources?: StudioSource[];
  peers?: { node: string; name: string }[];
  published?: string[];
};
export type LibraryAction =
  | { automatic: boolean }
  | { action: "subscribe"; name: string; peer?: string; url?: string }
  | { action: "check" | "remove"; id: string }
  | { action: "publish"; ids: string[] };
export type LibraryRequest = (action?: LibraryAction) => Promise<void>;
export type Definition = {
  discovery?: DiscoveryRule;
  schemaVersion: 2;
  name: string;
  driver: string;
  model?: string;
  options?: Record<string, OptionValue>;
  bindings?: Record<string, string>;
  panels?: string[];
  category?: string;
  interval?: number;
  metrics?: Metric[];
};
export type DeviceTemplate = {
  id: string;
  builtin: boolean;
  studio?: boolean;
  retired?: boolean;
  source?: string;
  replacement?: string;
  definition: Definition;
};
export function templateLabel(item: DeviceTemplate) {
  return [item.definition.name, item.source, item.retired ? "已锁定" : ""]
    .filter(Boolean)
    .join(" · ");
}
export type TemplateRequest = (
  action: "preview" | "save" | "remove",
  data: { id?: string; definition?: Definition; sample?: string },
) => Promise<{ id: string; definition: Definition; metrics?: Reading[] }>;
// Legacy nodes can still supply retired devices, profiles and custom templates.
// Preserve unrelated readers even when the user has given them a similar name.
export function retiredDevice(row: {
  kind?: string;
  model?: string;
  driver?: string;
  profile?: string;
  templateId?: string;
}) {
  return (
    row.kind === "cnc" ||
    row.driver === "udp-status" ||
    row.profile === "makera-cnc" ||
    row.model === "Makera CNC" ||
    (typeof row.templateId === "string" &&
      row.templateId.split("@", 1)[0].split(":").at(-1) === "makera-cnc")
  );
}

export const kindIcon = (kind?: string) =>
  kind === "3d"
    ? Box
    : kind === "photo"
      ? Images
      : Activity;
export const panelLabels: Record<string, string> = {
  camera: "现场画面",
  temperature: "温度与参数",
  materials: "耗材与槽位",
  queue: "打印队列",
  media: "介质与耗材",
};
export function formatReading(item: Reading) {
  if (item.value == null) return "—";
  if (typeof item.value === "boolean") return item.value ? "是" : "否";
  return String(item.value) + (item.unit ? " " + item.unit : "");
}

export function sameIdentity(a?: Definition, b?: Definition) {
  return (
    !!a &&
    !!b &&
    a.driver === b.driver &&
    a.model === b.model &&
    a.options?.manufacturer === b.options?.manufacturer
  );
}
export function blankDefinition(protocol: Protocol, name = ""): Definition {
  const base = { schemaVersion: 2 as const, name, driver: protocol.id };
  if (protocol.kind === "generic")
    return {
      ...base,
      category: "环境监测",
      interval: 15,
      metrics: [
        { label: "温度", path: "data.temperature", unit: "°C" },
        { label: "湿度", path: "data.humidity", unit: "%" },
      ],
    };
  const options = Object.fromEntries(
    protocol.sections.flatMap((s) => s.fields.map((f) => [f.key, f.default])),
  );
  return {
    ...base,
    model: "",
    options,
    ...(protocol.bindings.length
      ? {
          bindings: Object.fromEntries(
            protocol.bindings.map((f) => [f.key, f.default]),
          ),
        }
      : {}),
    panels: protocol.panels.filter(
      (k) => k !== "camera" || options.camera !== "none",
    ),
  };
}

export function optionText(field: OptionField, value?: OptionValue) {
  return (
    field.choices?.find((c) => c.value === value)?.label ??
    (value === "" || value === undefined ? "未填写" : String(value))
  );
}

export function discoveryText(rule?: DiscoveryRule) {
  if (!rule) return "手动添加";
  if ("models" in rule) return "广播型号 " + rule.models.join("、");
  const prefix = rule.namePrefix ? "名称以「" + rule.namePrefix + "」开头" : "";
  return [rule.service, prefix].filter(Boolean).join(" · ");
}

export function compareTemplate(
  spec: Definition,
  base: Definition,
  protocol: Protocol,
) {
  const rows: { field: string; current: string; expected: string }[] = [];
  if (discoveryText(spec.discovery) !== discoveryText(base.discovery)) {
    rows.push({
      field: "局域网发现",
      current: discoveryText(spec.discovery),
      expected: discoveryText(base.discovery),
    });
  }
  for (const s of protocol.sections)
    for (const f of s.fields) {
      const current = spec.options?.[f.key],
        expected = base.options?.[f.key];
      if (current !== expected)
        rows.push({
          field: f.label,
          current: optionText(f, current),
          expected: optionText(f, expected),
        });
    }
  for (const f of protocol.bindings) {
    const current = spec.bindings?.[f.key],
      expected = base.bindings?.[f.key];
    if (current !== expected)
      rows.push({
        field: f.label,
        current: current || "未填写",
        expected: expected || "未填写",
      });
  }
  for (const key of protocol.panels) {
    const current = spec.panels?.includes(key),
      expected = base.panels?.includes(key);
    if (current !== expected)
      rows.push({
        field: panelLabels[key],
        current: current ? "显示" : "隐藏",
        expected: expected ? "显示" : "隐藏",
      });
  }
  return rows;
}

/** Explain a proposed version change, including generic sensor definitions. */
export function revisionChanges(
  before: Definition,
  after: Definition,
  protocol: Protocol,
) {
  const rows = compareTemplate(before, after, protocol);
  for (const [key, field] of [
    ["name", "模板名称"],
    ["category", "设备分类"],
    ["interval", "读取间隔（秒）"],
  ] as const) {
    if (before[key] !== after[key])
      rows.push({
        field,
        current: String(before[key] ?? "—"),
        expected: String(after[key] ?? "—"),
      });
  }
  function readings(spec: Definition) {
    return (spec.metrics ?? []).map((m) =>
      [m.label, m.path, m.unit].filter(Boolean).join(" · "),
    );
  }
  const old = readings(before),
    next = readings(after);
  for (let i = 0; i < Math.max(old.length, next.length); i++) {
    if (old[i] !== next[i])
      rows.push({
        field: "读数 " + (i + 1),
        current: old[i] || "—",
        expected: next[i] || "—",
      });
  }
  if (!rows.length)
    rows.push({ field: "配置顺序", current: "原版", expected: "新版" });
  return rows;
}
