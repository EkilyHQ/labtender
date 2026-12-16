export const periods = { all: "累计", month: "本月", week: "近 7 天" };
export type Period = keyof typeof periods;
export const parts = {
  other: "其他",
  flush: "冲刷",
  tower: "擦料塔",
  unknown: "未拆分",
};
export type Metric = Record<keyof typeof parts | "total", number | null> & {
  covered: number;
  known: number;
};
type PeriodStats = {
  finished: number;
  cancelled: number;
  failed: number;
  pending: number;
  duplicates: number;
  unverified: number;
  recorded: number;
  elapsed: number | null;
  longest: number | null;
  parallel: number | null;
  occupied: number | null;
  changes: number | null;
  changeCoverage: number;
  palette: {
    count: number;
    known: number;
    top: { rgb: string; grams: number; name: string }[];
  };
  grams: Metric;
  seconds: Metric;
};
export type StudioReport = {
  periods: Record<Period, PeriodStats>;
  hosts: number;
  offline: number;
  unavailable: number;
  incomplete: boolean;
};

export function boundaries(now: number) {
  // Local calendar days, including today. Midnight can cross a DST change.
  const date = new Date(now * 1000);
  const start = (d: number) =>
    new Date(date.getFullYear(), date.getMonth(), d).getTime() / 1000;
  return "month=" + start(1) + "&week=" + start(date.getDate() - 6);
}

export function weight(g: number | null, exact = false) {
  if (g === null) return "未知";
  if (g > 0 && g < 0.01) return "<0.01 g";
  if (g >= 1000 && !exact) return (g / 1000).toFixed(2) + " kg";
  return Number(g.toFixed(2)) + " g";
}

export function duration(seconds: number | null) {
  if (seconds === null) return "未知";
  if (seconds > 0 && seconds < 1) return "<1 秒";
  const s = Math.round(seconds);
  const m = Math.floor(s / 60);
  if (s < 60) return s + " 秒";
  if (m < 60) return m + " 分" + (s % 60 ? " " + (s % 60) + " 秒" : "");
  return Math.floor(m / 60) + " 小时" + (m % 60 ? " " + (m % 60) + " 分" : "");
}
