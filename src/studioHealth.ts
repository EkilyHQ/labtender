import { computed, ref, shallowRef, watch } from "vue";
import type { SharedNode } from "./mesh";

// Diagnostics belong to this dashboard session. Never persist URLs, response
// bodies, task data or credentials. Member IDs are resolved in the current
// workspace only, never interpreted as a name or a destination.
type Event = {
  time: number;
  tick: number;
  area: string;
  detail: string;
  node?: string;
};
const events = shallowRef<Event[]>([]);
export const healthEvents = computed(() => events.value);
let links: Map<string, string> | undefined;
let disconnected = false;
export function clearHealth() {
  events.value = [];
  links = undefined;
  disconnected = false;
}
export function logHealth(area: string, detail: string, node?: string) {
  const time = Date.now(), tick = performance.now();
  const last = events.value.find((e) => e.area === area && e.node === node);
  if (last && last.detail === detail && tick - last.tick < 30000) return;
  events.value = [{ time, tick, area, detail, node }, ...events.value.slice(0, 49)];
}
export function observeLinks(nodes: SharedNode[]) {
  const next = new Map<string, string>();
  for (const n of nodes) {
    const route = n.offline ? "offline" : n.via || "direct";
    next.set(n.nodeId, route);
    if (links && links.get(n.nodeId) !== route)
      logHealth(
        "工作室",
        n.offline ? "暂时离线" : n.via ? "经工作室中转" : "已直连",
        n.nodeId,
      );
  }
  links = next;
  if (disconnected) {
    disconnected = false;
    logHealth("看板", "已恢复实时状态");
  }
}
export function lostFeed() {
  if (disconnected) return;
  disconnected = true;
  logHealth("看板", "设备状态流中断，已暂停实时操作");
}
export function readEvent(url: string, message: string) {
  const node = /^\/manage\/mesh\/peer\/([a-f0-9]{32})\//.exec(url)?.[1];
  const area = url.includes("/print-history")
    ? "打印历史"
    : url.includes("/materials")
      ? "耗材库"
      : url.includes("/print-timeline")
        ? "时间线"
        : url.includes("/studio-report")
          ? "战报"
          : url.includes("/files")
            ? "文件"
            : "工作室";
  logHealth(area, message, node);
}

// A brief operation needs no spinner. Tie the notice to its request and
// cancel it on navigation, target change or an immediate cache hit.
export function useDelayed(test: () => boolean, ms = 700) {
  const shown = ref(false);
  watch(
    test,
    (busy, _, clean) => {
      shown.value = false;
      if (!busy) return;
      const timer = window.setTimeout(() => (shown.value = true), ms);
      clean(() => clearTimeout(timer));
    },
    { immediate: true },
  );
  return shown;
}

export function updatedAt(seconds?: number | null) {
  if (!seconds || !Number.isFinite(seconds)) return "暂无记录";
  const at = new Date(seconds * 1000);
  if (!Number.isFinite(at.getTime())) return "暂无记录";
  const day = new Date().toDateString() === at.toDateString();
  return (
    "更新于 " +
    at.toLocaleString("zh-CN", {
      ...(day ? {} : { month: "numeric", day: "numeric" }),
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    })
  );
}
