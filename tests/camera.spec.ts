import { expect, test } from "@playwright/test";
test("single continuous JPEG feed, zoom, retry and teardown", async ({
  page,
}) => {
  await page.route("**/api/v1/events*", (r) => r.abort());
  await page.route("**/api/v1/overview", async (r) => {
    const response = await r.fetch();
    await r.fulfill({ json: { ...(await response.json()), demo: false } });
  });
  await page.addInitScript(() => {
    const original = window.fetch;
    let starts = 0;
    window.fetch = async (input, opts) => {
      if (!String(input).endsWith("/live")) return original(input, opts);
      document.body.dataset.accept =
        new Headers(opts?.headers).get("accept") ?? "";
      document.body.dataset.starts = String(++starts);
      if (starts === 1) return new Response(null, { status: 503 });
      const canvas = document.createElement("canvas");
      const jpeg = await (
        await new Promise<Blob>((resolve) =>
          canvas.toBlob((b) => resolve(b!), "image/jpeg"),
        )
      ).arrayBuffer();
      return new Response(
        new ReadableStream({
          start(c) {
            const emit = () => {
              c.enqueue(
                new TextEncoder().encode(
                  "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " +
                    jpeg.byteLength +
                    "\r\n\r\n",
                ),
              );
              c.enqueue(new Uint8Array(jpeg));
              c.enqueue(new Uint8Array([13, 10]));
            };
            emit();
            const interval = setInterval(emit, 300);
            opts?.signal?.addEventListener("abort", () => {
              clearInterval(interval);
              c.close();
              document.body.dataset.stopped = "yes";
            });
          },
        }),
      );
    };
  });
  await page.goto("/#a1");
  const camera = page.locator(".camera");
  await expect(camera).toBeVisible();
  await expect(camera.locator(".frame").getByText(/重连|中断/)).toHaveCount(0);
  await expect(camera.getByRole("switch")).toHaveCount(0);
  await expect(camera.getByTitle("刷新画面")).toHaveCount(0);
  const image = camera.locator(".frame img");
  await expect(image).toBeVisible({ timeout: 8000 });
  await expect(page.locator("body")).toHaveAttribute(
    "data-accept",
    "application/octet-stream",
  );
  const first = await image.getAttribute("src");
  await expect(image).not.toHaveAttribute("src", first!);
  // Changing columns must not replace the feed or close the task preview.
  const frame = await camera.locator(".frame").elementHandle();
  const origin = await camera.boundingBox();
  await page.locator("button.task-line").click();
  await expect(page.locator("canvas.geometry[data-ready=true]")).toBeVisible();
  expect((await camera.boundingBox())!.y).toBe(origin!.y);
  for (const width of [390, 1268]) {
    await page.setViewportSize({ width, height: 850 });
    await expect(
      page.getByRole("dialog", { name: /当前任务详情/ }),
    ).toBeVisible();
    expect(await frame!.evaluate((el) => el.isConnected)).toBe(true);
    const previous = await image.getAttribute("src");
    await expect(image).not.toHaveAttribute("src", previous!);
    await expect(page.locator("body")).toHaveAttribute("data-starts", "2");
  }
  await page.keyboard.press("Escape");
  await expect(page.locator("button.task-line")).toBeFocused();
  await camera.getByTitle("全屏查看").click();
  await expect(page.getByRole("dialog").locator("img")).toBeVisible();
  await page.getByLabel("放大", { exact: true }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("body")).toHaveAttribute("data-starts", "2");
  await page.goto("/#materials");
  await expect(page.locator("body")).toHaveAttribute("data-stopped", "yes");
});
