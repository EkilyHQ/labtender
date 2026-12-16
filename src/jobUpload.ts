import { address, route } from "./mesh";
import type { PreviewInfo } from "./fileLibrary";

export type UploadPreview = {
  device: string;
  upload: string;
  info: PreviewInfo;
  image?: string;
};
export function uploadPaths(source: UploadPreview, signal: AbortSignal) {
  return fetch(route(source.device, "/manage/jobs/paths"), {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
    signal,
    body: JSON.stringify({
      device: address(source.device).id,
      upload: source.upload,
      plate: source.info.plate,
    }),
  });
}

export type Project = {
  project: true;
  model: string;
  plates: number[];
  sha256: string;
};
export type Upload = {
  project?: false;
  sha256?: string;
  upload: string;
  model: string;
  plates: number[];
};
export const maxFile = 24 * 1024 ** 2;

export function uploadFile(
  device: string,
  file: File,
  signal: AbortSignal,
): Promise<Upload | Project>;
export function uploadFile(
  device: string,
  file: Blob,
  signal: AbortSignal,
  media: string,
): Promise<{ upload: string; media: string }>;
export async function uploadFile(
  device: string,
  file: Blob,
  signal: AbortSignal,
  media?: string,
): Promise<Upload | Project | { upload: string; media: string }> {
  const params = new URLSearchParams({ device: address(device).id });
  if (media) params.set("media", media);
  const response = await fetch(route(device, "/manage/jobs/upload?" + params), {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Labtender": "manage",
      ...(file instanceof File
        ? { "X-Labtender-Filename": encodeURIComponent(file.name) }
        : {}),
    },
    body: file,
    signal,
  });
  if (response.status === 403) throw Error("当前连接没有打印权限");
  const data = await response.json();
  if (
    !media &&
    response.ok &&
    data.project === true &&
    Array.isArray(data.plates) &&
    data.plates.length &&
    typeof data.model === "string"
  )
    return data;
  if (
    !response.ok ||
    typeof data.upload !== "string" ||
    (media
      ? data.media !== media
      : !Array.isArray(data.plates) || !data.plates.length)
  )
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "无法读取文件，请重新选择",
    );
  return data;
}

export function discard(device: string, upload?: string) {
  if (!upload) return;
  void fetch(route(device, "/manage/jobs/discard"), {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
    body: JSON.stringify({ upload }),
    keepalive: true,
  }).catch(() => {}); // The collector also expires abandoned uploads.
}
