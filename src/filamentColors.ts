export type FilamentColor = {
  color?: string | null;
  colorName?: string;
  colorNumber?: string;
  colorSource?: "tray_id_name" | "rgb";
};

export function colorName(row: FilamentColor) {
  return row.colorName ?? (row.color ? "#" + row.color : "颜色未知");
}
