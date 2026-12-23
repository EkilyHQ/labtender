import { ref } from "vue";

export const studioReady = ref(false);

export class ManagementDenied extends Error {}

/** Isolated management actions. Do not retry an ambiguous write. */
export async function manager<T>(
  url: string,
  signal: AbortSignal,
  payload?: object | File,
): Promise<T> {
  const file = payload instanceof File;
  const options: RequestInit = {
    signal: AbortSignal.any([
      signal,
      AbortSignal.timeout(payload ? 90000 : 20000),
    ]),
    cache: "no-store",
    ...(payload
      ? {
          method: "POST",
          headers: {
            "X-Labtender": "manage",
            "Content-Type": file
              ? "application/octet-stream"
              : "application/json",
            ...(file
              ? { "X-Labtender-Filename": encodeURIComponent(payload.name) }
              : {}),
          },
          body: file ? payload : JSON.stringify(payload),
        }
      : {}),
  };
  const res = await fetch(url, options).catch(() => null);
  const value = await res?.json().catch(() => null);
  if (res?.status === 401 || res?.status === 403)
    throw new ManagementDenied("访问权限已失效，请重新授权。");
  if (!res?.ok || !value) {
    if (typeof value?.detail === "string" && value.detail !== "Not Found")
      throw Error(value.detail);
    if (res?.status === 404) throw Error("主机版本不支持或记录已不可用。");
    throw Error(
      payload ? "未能确认操作结果，请刷新核对。" : "暂时无法读取，请稍后重试。",
    );
  }
  return value;
}
