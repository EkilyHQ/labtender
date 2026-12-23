import { active, type Device } from "./devices";

export type TimelineTask = {
  id: number;
  device: string;
  physical?: string;
  task: string;
  state: string;
  open: boolean;
  calibration?: boolean;
  first: number;
  ended: number | null;
  seen: number;
};

const HOUR = 3600;
const clock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
export const hhmm = (seconds: number) => clock.format(seconds * 1000);

function dayTime(seconds: number, now: number) {
  const date = new Date(seconds * 1000);
  const today = new Date(now * 1000);
  const day =
    date.toDateString() === today.toDateString()
      ? ""
      : date.getMonth() + 1 + "/" + date.getDate() + " ";
  return day + hhmm(seconds);
}

// Only use a reported finish or an idle machine. A pause, an ambiguous
// dispatch or an unknown duration also leaves subsequent starts unknown.
export function queuePlan(device: Device, now: number) {
  const slots = [];
  let at = now;
  if (device.kind !== "3d" || !device.online || device.queueError ||
      device.printQueue?.incomplete || device.printQueue?.needsOrder || device.printQueue?.snapshotAt) return [];
  if (
    device.state === "RUNNING" &&
    device.minutes != null &&
    Number.isFinite(device.minutes) &&
    device.minutes >= 0
  )
    at += device.minutes * 60;
  else if (
    !["IDLE", "CANCELLED", "CANCELED", "FINISH"].includes(device.state) ||
    device.errors.length
  )
    return [];
  for (const item of device.printQueue?.items ?? []) {
    if (
      item.review ||
      !item.seconds ||
      !Number.isFinite(item.seconds) ||
      item.seconds <= 0
    )
      break;
    slots.push({ item, start: at, end: at + item.seconds });
    at += item.seconds;
  }
  return slots;
}

// Keep the live window still between hour boundaries. Browsing uses a
// separate absolute start so changes in ETA do not move the selected time.
export function timelineBounds(
  now: number,
  hours: number,
  through: number,
  earliest: number,
) {
  const hour =
    Math.floor(now / 60) * 60 - new Date(now * 1000).getMinutes() * 60;
  const span = hours * HOUR;
  const future = Math.ceil((through - hour) / HOUR);
  const past = Math.max(
    Math.ceil(hours / 4),
    Math.min(Math.floor(hours * 0.8), hours - future),
  );
  const home = hour - past * HOUR;
  const step = span / 6;
  const first = Math.floor(earliest / HOUR) * HOUR;
  const min = Math.max(hour - 7 * 24 * HOUR, Math.min(hour - 24 * HOUR, first));
  // Allow the last queued plate to scroll fully into view.
  const max = Math.max(hour, hour + future * HOUR + step - span);
  return { home, min, max, span, step };
}

export function windowFor(
  now: number,
  bounds: ReturnType<typeof timelineBounds>,
  start: number,
) {
  const { span, step } = bounds;
  const end = start + span;
  const position = (time: number) => ((time - start) * 100) / span;
  // Wall-clock ticks do not shift when live estimates change during a pan.
  const midnight = new Date(start * 1000).setHours(0, 0, 0, 0) / 1000;
  const first = midnight + Math.ceil((start - midnight) / step) * step;
  const ticks = [];
  for (let time = first; time <= end; time += step)
    ticks.push({
      time,
      left: position(time),
      label: hhmm(time),
      major: (time - midnight) % (2 * step) === 0,
    });
  const day = (at: number) => {
    const d = new Date(at * 1000);
    return d.getMonth() + 1 + "/" + d.getDate();
  };
  const days =
    day(start) === day(end) ? day(start) : day(start) + " – " + day(end);
  const marker = position(now);
  return {
    now,
    start,
    end,
    days,
    position,
    ticks,
    marker,
    live: marker >= 0 && marker <= 100,
  };
}

const colors: Record<string, string> = {
  RUNNING: "running",
  PREPARE: "running",
  SLICING: "running",
  FINISH: "done",
  CANCELLED: "cancel",
  CANCELED: "cancel",
  FAILED: "failed",
  PAUSE: "paused",
};
const states: Record<string, string> = {
  RUNNING: "进行中",
  PREPARE: "准备中",
  SLICING: "切片中",
  FINISH: "已完成",
  CANCELLED: "已取消",
  CANCELED: "已取消",
  FAILED: "失败",
  PAUSE: "已暂停",
  UNKNOWN: "结果未知",
  OFFLINE: "待确认",
};

export function intervals(
  tasks: TimelineTask[],
  device: Device,
  now: number,
  plan: ReturnType<typeof queuePlan>,
) {
  const bars = [];
  for (const task of tasks) {
    if (
      task.device !== device.id ||
      !Number.isFinite(task.first) ||
      task.first > now
    )
      continue;
    let state = task.state;
    // On disconnect, stop at the last report. Do not stretch an old run to
    // the present or borrow a new task's ETA while history is refreshing.
    if (task.open) {
      if (!device.online || device.jobsError) state = "OFFLINE";
      else if (device.kind === "photo") {
        const live = device.photoJobs?.find(
          (j) => j.task === task.task && ["RUNNING", "PAUSE"].includes(j.state),
        );
        if (!live) continue;
        state = live.state;
      } else {
        if (!active(device) || task.task !== device.task?.slice(0, 256))
          continue;
        state = device.state;
      }
    }
    const current = task.open && state !== "OFFLINE";
    const reported = current ? now : Math.min(now, task.ended ?? task.seen);
    if (!Number.isFinite(reported) || reported < task.first) continue;
    const eta =
      current &&
      state === "RUNNING" &&
      device.kind === "3d" &&
      device.minutes != null &&
      Number.isFinite(device.minutes) &&
      device.minutes > 0
        ? now + device.minutes * 60
        : null;
    const title = task.calibration ? "自动校准" : task.task || "未命名任务";
    const finish = eta
      ? "预计 " + dayTime(eta, now)
      : current
        ? "现在"
        : (task.ended == null ? "最后记录 " : "") + dayTime(reported, now);
    bars.push({
      id: (device.meshNode ? device.meshNode + ":" : "") + String(task.id),
      target: {
        kind: "record" as const,
        record: task.id,
        device: device.id,
        task: task.task,
        live: current && device.kind === "3d",
        jobId: device.jobId,
      },
      closed: task.open === false,
      order: null,
      calibration: task.calibration,
      title,
      compact: task.calibration
        ? "校准"
        : title.replace(/-[a-f0-9]{8}$/i, "") || title,
      label: states[state] ?? "未知",
      color: colors[state] ?? "unknown",
      interval: dayTime(task.first, now) + " – " + finish,
      from: task.first,
      to: eta ?? reported,
      forecastFrom: eta ? reported : null,
    });
  }
  for (const [index, { item, start: from, end: to }] of plan.entries()) {
    bars.push({
      id: "queue:" + device.id + ":" + item.id,
      target: {
        kind: "queue" as const,
        device: device.id,
        entry: item.id,
        task: item.task,
      },
      calibration: false,
      title: item.task,
      compact: item.task.replace(/-[a-f0-9]{8}$/i, "") || item.task,
      label: "排队中 · 第 " + (index + 1) + " 项",
      color: "queued",
      closed: false,
      order: index + 1,
      interval: "预计 " + dayTime(from, now) + " – " + dayTime(to, now),
      from,
      to,
      forecastFrom: null,
    });
  }
  return bars.sort(
    (a, b) =>
      a.from - b.from || a.id.localeCompare(b.id, "en", { numeric: true }),
  );
}

// Clip only the visible portion while panning. Labels and original times
// stay intact, even when only the forecast or tail of a plate is visible.
export function visibleBars(
  bars: ReturnType<typeof intervals>,
  { start, end, position }: ReturnType<typeof windowFor>,
) {
  return bars
    .filter((b) => b.from < end && b.to > start)
    .map((b) => {
      const from = Math.max(start, b.from);
      const to = Math.min(end, b.to);
      return {
        ...b,
        left: position(from),
        width: position(to) - position(from),
        forecast:
          b.forecastFrom == null || to <= from
            ? 0
            : ((to - Math.max(from, Math.min(to, b.forecastFrom))) /
                (to - from)) *
              100,
        clippedStart: b.from < start,
        clippedEnd: b.to > end,
      };
    });
}
