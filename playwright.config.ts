import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  outputDir: "artifacts/test-results",
  use: {
    baseURL: "http://127.0.0.1:18184",
    launchOptions: { executablePath: process.env.TEST_CHROMIUM },
  },
  webServer: {
    command:
      "LABTENDER_DEMO=1 python -m uvicorn app:app --no-proxy-headers --port 18184",
    url: "http://127.0.0.1:18184/healthz",
  },
});
