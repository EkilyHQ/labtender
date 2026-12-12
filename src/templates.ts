import { Box, Factory, Images, Activity } from "lucide-vue-next";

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
export type Definition = {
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
  definition: Definition;
};
export type TemplateRequest = (
  action: "preview" | "save" | "remove",
  data: { id?: string; definition?: Definition; sample?: string },
) => Promise<{ id: string; definition: Definition; metrics?: Reading[] }>;
export const kindIcon = (kind?: string) =>
  kind === "3d"
    ? Box
    : kind === "photo"
      ? Images
      : kind === "cnc"
        ? Factory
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

export function compareTemplate(
  spec: Definition,
  base: Definition,
  protocol: Protocol,
) {
  const rows: { field: string; current: string; expected: string }[] = [];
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
