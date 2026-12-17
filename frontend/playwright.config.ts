import { defineConfig } from "@playwright/test";

// Runs against an already running stack (docker compose). Uses the installed Google Chrome.
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  timeout: Number(process.env.E2E_TIMEOUT ?? 60_000),
  expect: { timeout: Number(process.env.E2E_EXPECT_TIMEOUT ?? 15_000) },
  forbidOnly: !!process.env.CI,
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:8080",
    channel: "chrome",
    viewport: { width: 1400, height: 900 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
});
