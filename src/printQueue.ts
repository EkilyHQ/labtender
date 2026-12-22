import { address, route } from "./mesh";
import type { Device, PrintQueue } from "./devices";

type Edit =
  | { record: number }
  | { upload: string; plate: number }
  | { entry: number; position?: number };

export async function editQueue(
  device: Device,
  change: Edit,
): Promise<PrintQueue> {
  const revision = device.printQueue?.revision;
  if (revision == null || device.queueError)
    throw Error("队列暂不可用，请稍后重试");
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(route(device.id, "/manage/reprint/queue"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
      body: JSON.stringify({ device: address(device.id).id, revision, ...change }),
      signal: controller.signal,
    });
    if ([401, 403].includes(response.status)) throw Error("当前没有队列管理权限");
    if (response.status >= 500 || response.status === 408)
      throw Error("未收到更新结果，请先核对队列");
    const data = await response.json();
    if (!response.ok)
      throw Error(
        typeof data.detail === "string" ? data.detail : "队列更新失败",
      );
    if (data.revision !== revision + 1 || !Array.isArray(data.items))
      throw new TypeError();
    return data;
  } catch (e) {
    if (e instanceof Error && e.name === "Error") throw e;
    throw Error("未收到更新结果，请先核对队列");
  } finally {
    clearTimeout(timer);
  }
}
