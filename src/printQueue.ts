import { address, route } from "./mesh";
import type { Device, PrintQueue } from "./devices";

export function operationId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join("");
}

// A missing reply only triggers a read. Never stage the bytes or submit the
// mutation again, even after switching from one connection to another.
export async function queueReceipt(op: string, physical: string, revision: number, planId?: string, signal?: AbortSignal) {
  for (const delay of [0, 650, 1800]) {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    if (signal?.aborted) return;
    try {
      const timeout = AbortSignal.timeout(3000);
      const result = await fetch("/manage/studio/operations/" + op + "?physical=" + encodeURIComponent(physical), {
        cache: "no-store", signal: signal ? AbortSignal.any([timeout, signal]) : timeout,
      });
      if (result.status === 401 || result.status === 403) return;
      if (result.ok) {
        const value = await result.json();
        if (value.queue?.revision === revision + 1 && value.queue.planId === planId &&
            Array.isArray(value.queue.items)) return value.queue as PrintQueue;
        return;
      }
    } catch {
      // A late acknowledgement may be persisted by another member.
    }
  }
}

type Edit =
  | { record: number }
  | { upload: string; plate: number }
  | { entry: number; position?: number };

export async function editQueue(
  device: Device,
  change: Edit,
): Promise<PrintQueue> {
  const revision = device.printQueue?.revision;
  if (revision == null || revision < 0 || device.printQueue?.readOnly || device.queueError)
    throw Error("队列暂不可用，请稍后重试");
  const controller = new AbortController();
  const op = device.studioPlan && device.studioPhysical ? operationId() : undefined;
  let uncertain = true;
  const timer = window.setTimeout(() => controller.abort(), 20000);
  try {
    // Ordering and removal belong to the plan. Only a transient upload or
    // a historic slice still needs validation on its preparation endpoint.
    const item = "entry" in change && op
      ? device.printQueue?.items.find(i => i.id === change.entry)
      : undefined;
    const direct = !!item?.taskId && "entry" in change;
    const payload = direct ? {
      action: change.position == null ? "removed" : "position",
      physical: device.studioPhysical, taskId: item.taskId, revision, op, ...change,
    } : { device: address(device.id).id, revision, op, ...change };
    const response = await fetch(direct ? "/manage/studio/tasks" : route(device.id, "/manage/reprint/queue"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    uncertain = response.ok || response.status === 408 || response.status >= 500;
    if ([401, 403].includes(response.status)) throw Error("当前没有队列管理权限");
    if (response.status >= 500 || response.status === 408)
      throw Error("未收到更新结果，请先核对队列");
    const body = await response.json();
    const data = direct && response.ok ? body.queue : body;
    if (!response.ok)
      throw Error(
        typeof data.detail === "string" ? data.detail : "队列更新失败",
      );
    if (data.revision !== revision + 1 || data.planId !== device.printQueue?.planId || !Array.isArray(data.items))
      throw new TypeError();
    return data;
  } catch (e) {
    if (op && uncertain && device.studioPhysical) {
      const receipt = await queueReceipt(op, device.studioPhysical, revision, device.printQueue?.planId);
      if (receipt) return receipt;
    }
    if (e instanceof Error && e.name === "Error") throw e;
    throw Error("未收到更新结果，请先核对队列");
  } finally {
    clearTimeout(timer);
  }
}
