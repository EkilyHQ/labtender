import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  outputDir: "artifacts/test-results",
  use: {
    baseURL: "http://127.0.0.1:18184",
    launchOptions: { executablePath: process.env.TEST_CHROMIUM },
  },
  // Template lifecycle tests modify a separate in-memory catalog.
  webServer: [18184, 18186].map((port) => ({
    command: `LABTENDER_DEMO=1 LABTENDER_PORT=${port} LABTENDER_ADMIN_PORT=${port + 1} python serve.py`,
    url: `http://127.0.0.1:${port}/healthz`,
  })),
});
