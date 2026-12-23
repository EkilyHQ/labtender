import type { BedLabel } from "./dataset";

export type Prediction = {
  label: Exclude<BedLabel, "pending">;
  strength: number | null;
  reason: "dark" | "flat" | "unfamiliar" | "weak" | "validation" | "match";
  version: string;
};
type Metrics = Record<
  | "total"
  | "dark"
  | "flat"
  | "ungrouped"
  | "unlabeled"
  | "similar"
  | "conflicts"
  | "groups"
  | "train"
  | "trainOccupied"
  | "validation"
  | "validationGroups"
  | "occupied"
  | "occupiedGroups"
  | "falseClear"
  | "uncertain"
  | "correct"
  | "clearHits"
  | "linkedByTime",
  number
>;
type Model = {
  version: string;
  created: number;
  damaged?: boolean;
  metrics?: Metrics;
  clearAllowed?: boolean;
};
export type CameraModel = {
  studio?: boolean;
  camera: string;
  device: string | null;
  name: string | null;
  clear: number;
  occupied: number;
  active: string | null;
  previous: string | null;
  versions: Model[];
};
export type BedModelsStatus = {
  cameras: CameraModel[];
  enabled: boolean;
  workers: {
    node: string;
    name: string;
    capability: "bed-train" | "bed-infer";
    transport: "local" | "lan" | "tailscale";
    busy: boolean;
  }[];
  jobs: {
    id: string;
    camera: string;
    action: "train" | "distribute";
    phase: string;
    progress: number;
    attempts: number;
    reasons?: { name: string; reason: string }[];
    waiting?: number;
    message: string;
    worker: string;
  }[];
};

export function taskID() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}
export async function bedAI<T>(signal: AbortSignal, body?: object): Promise<T> {
  const response = await fetch("/manage/bed-ai", {
    signal: AbortSignal.any([
      signal,
      AbortSignal.timeout(body ? 45000 : 10000),
    ]),
    cache: "no-store",
    headers: {
      "X-Labtender": "manage",
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    method: body ? "POST" : "GET",
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    throw Error(typeof detail === "string" ? detail : "暂时无法读取清床模型");
  }
  return response.json();
}
