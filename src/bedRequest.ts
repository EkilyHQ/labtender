export async function bedRequest(
  device: string,
  action: string,
  data: object,
  signal: AbortSignal,
) {
  const response = await fetch("/manage/bed/" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Labtender": "manage" },
    body: JSON.stringify({ device, ...data }),
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
  });
  if (response.status === 403) throw Error("当前连接没有查看清床照片的权限");
  const result = await response.json();
  if (!response.ok) throw Error(result.detail || "无法读取标注记录");
  return result;
}
