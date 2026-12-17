import type { Device } from "./devices";
export type Reel = {
  id: number;
  color: string;
  type?: string;
  colorName?: string;
};
const rgb = (value?: string | null) =>
  value?.match(/^#?([a-f0-9]{6})(?:[a-f0-9]{2})?$/i)?.[1].toUpperCase();
const material = (value?: string | null) => value?.trim().toUpperCase();
export function liveReel(
  f: Reel,
  all: Reel[],
  device: Pick<Device, "online" | "meshOnline" | "materials">,
  nozzleFor: (id: number) => number | undefined,
) {
  const color = rgb(f.color);
  const matches = (r: Reel) =>
    color === rgb(r.color) && material(f.type) === material(r.type);
  const nozzle = nozzleFor(f.id);
  const result = (status: string, active = false) => ({
    active,
    label: [
      "切片耗材 " + f.id,
      f.type,
      f.colorName,
      color ? "#" + color : "颜色未知",
      status,
    ]
      .filter(Boolean)
      .join(" · "),
  });
  if (!device.online || device.meshOnline === false)
    return result("设备离线，槽位未确认");
  const trays = (device.materials ?? []).filter(
    (t) =>
      t.status === "loaded" &&
      color &&
      color === rgb(t.color) &&
      material(f.type) &&
      material(f.type) === material(t.type) &&
      (!nozzle || !t.nozzle || nozzle === t.nozzle),
  );
  if (!trays.length) return result("槽位未确认");
  const current = trays.filter((t) => t.active);
  const tray = current.length === 1 ? current[0] : undefined;
  const active =
    !!tray &&
    all.filter(
      (r) =>
        matches(r) &&
        (!tray.nozzle || !nozzleFor(r.id) || tray.nozzle === nozzleFor(r.id)),
    ).length === 1;
  const describe = (t: (typeof trays)[number]) =>
    [
      t.label,
      t.nozzle ? "喷嘴 " + t.nozzle : null,
      t.materialName,
      t.colorName,
      t.remaining != null && t.remaining >= 0 && t.remaining <= 100
        ? "余量 " + t.remaining + "%"
        : "余量未知",
    ]
      .filter(Boolean)
      .join(" · ");
  if (active && tray)
    return result("正在使用（颜色与材质匹配） · " + describe(tray), true);
  return result(
    (trays.length === 1 ? "当前匹配 · " : "候选 · ") +
      trays.map(describe).join("；"),
  );
}
