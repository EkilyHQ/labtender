import { Box, Factory, Images, Activity } from "lucide-vue-next";

export type Profile = {
  id: string;
  model: string;
  name: string;
  kind: string;
  driver: string;
  protocol: string;
  help: string;
  inputs: string[];
  panels: string[];
};
export type Metric = { label: string; path: string; unit: string };
export type Reading = Omit<Metric, "path"> & {
  value: string | number | boolean | null;
};
export type Definition = {
  schemaVersion: 1;
  name: string;
  profile: string;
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
