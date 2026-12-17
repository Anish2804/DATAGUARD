import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const SAMPLES = resolve(process.cwd(), "../data/samples");
const manifest = JSON.parse(readFileSync(resolve(SAMPLES, "customer_data_sample_manifest.json"), "utf-8"));
const labels = manifest.label_counts as Record<string, number>;
const EMAIL_FAILURES = labels["EMAIL_FORMAT:email"] + labels["LIMITATION:EMAIL_FORMAT:email"];
const AGE_FAILURES = labels["NUMERIC_MIN_MAX:age"];
const RUN = Date.now();
const created: string[] = [];

async function uploadByApi(request: APIRequestContext, sample: string, name: string): Promise<string> {
  const r = await request.post("/api/v1/datasets/upload", {
    multipart: { file: { name, mimeType: "text/csv", buffer: readFileSync(resolve(SAMPLES, sample)) } },
  });
  expect(r.status()).toBe(201);
  const id = (await r.json()).dataset.id as string;
  created.push(id);
  await expect.poll(async () => (await (await request.get(`/api/v1/datasets/${id}`)).json()).status).toBe("READY");
  return id;
}

async function chooseAndUpload(page: Page, name: string, buffer: Buffer) {
  await page.getByLabel("Dataset file").setInputFiles({ name, mimeType: "application/octet-stream", buffer });
  await page.getByRole("button", { name: "Upload", exact: true }).click();
}

const ruleCard = (page: Page, code: string) =>
  page.locator("section").filter({ has: page.getByRole("button", { name: "Remove" }) }).filter({ hasText: code });

// Requests go through `page.request` so they share the page's cookie: in the public demo each browser sees only its own data.
test.afterAll(async ({ request }) => {
  for (const id of created) await request.delete(`/api/v1/datasets/${id}`);
});

test("upload, validate, read the report and filter issues", async ({ page }) => {
  const name = `e2e-${RUN}.csv`;
  await page.goto("/datasets");
  await page.getByRole("button", { name: "Upload", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Choose a file first");

  await chooseAndUpload(page, name, readFileSync(resolve(SAMPLES, "customer_data_sample.csv")));
  const row = page.getByRole("row").filter({ hasText: name });
  await expect(row).toContainText("READY"); // without reloading the page
  await expect(row).toContainText("1,000");
  const href = await row.getByRole("link", { name }).getAttribute("href");
  created.push(href!.split("/").pop()!);

  await row.getByRole("link", { name: "Validate" }).click();
  await page.getByRole("button", { name: "Add EMAIL_FORMAT" }).click();
  await ruleCard(page, "EMAIL_FORMAT").getByLabel("column", { exact: true }).selectOption("email");
  await page.getByRole("button", { name: "Add NUMERIC_MIN_MAX" }).click();
  const range = ruleCard(page, "NUMERIC_MIN_MAX");
  await range.getByLabel("column", { exact: true }).selectOption("age");
  await range.getByLabel("min", { exact: true }).fill("0");
  await range.getByLabel("max", { exact: true }).fill("120");
  await page.getByRole("button", { name: /Run validation \(2 rules\)/ }).click();

  await expect(page).toHaveURL(/\/jobs\/[0-9a-f-]{36}$/);
  const emailRow = page.getByRole("row").filter({ hasText: "EMAIL_FORMAT" });
  await expect(emailRow.getByRole("link", { name: String(EMAIL_FAILURES), exact: true })).toBeVisible();
  await expect(page.getByRole("row").filter({ hasText: "NUMERIC_MIN_MAX" })
    .getByRole("link", { name: String(AGE_FAILURES), exact: true })).toBeVisible();

  await emailRow.getByRole("link", { name: String(EMAIL_FAILURES), exact: true }).click();
  await expect(page.getByText(`${EMAIL_FAILURES} total`)).toBeVisible();
  await page.getByLabel("Filter rule").selectOption("NUMERIC_MIN_MAX");
  await expect(page.getByText(`${AGE_FAILURES} total`)).toBeVisible();
  await page.getByLabel("Search messages").fill("no-such-message");
  await expect(page.getByText("No issues match these filters.")).toBeVisible();
});

test("a workflow file is rejected with an explanation", async ({ page }) => {
  await page.goto("/datasets");
  await chooseAndUpload(page, "workflow.json", Buffer.from(JSON.stringify({ name: "workflow", tasks: [] }, null, 2)));
  await expect(page.getByRole("alert")).toContainText("single multi-line object");
});

test("schema monitor reports drift against a saved baseline", async ({ page }) => {
  const base = `e2e-base-${RUN}.csv`;
  const next = `e2e-next-${RUN}.csv`;
  await uploadByApi(page.request, "customer_data_sample.csv", base);
  await uploadByApi(page.request, "customer_data_v2_drift.csv", next);
  await page.goto("/schema");
  await page.getByLabel("Dataset", { exact: true }).selectOption({ label: base });
  await page.getByLabel("Baseline name").fill(`e2e-${RUN}`);
  await page.getByRole("button", { name: "Save as baseline" }).click();
  await expect(page.getByText(/Saved baseline/)).toBeVisible();
  await page.getByLabel("Dataset", { exact: true }).selectOption({ label: next });
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByText("drift detected")).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: /^loyalty_tier$/ })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: /^phone → phone_number/ })).toBeVisible();
});

test("every page renders real data without browser errors", async ({ page }, info) => {
  const id = await uploadByApi(page.request, "customer_data_sample.csv", `e2e-pages-${RUN}.csv`);
  const submitted = await page.request.post(`/api/v1/datasets/${id}/validate`, {
    data: { rules: [{ rule_code: "EMAIL_FORMAT", config: { column: "email" } }] },
  });
  const job = (await submitted.json()).id as string;
  await expect.poll(async () => (await (await page.request.get(`/api/v1/validation-jobs/${job}`)).json()).status).toBe("COMPLETED");

  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(`${page.url()}: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") problems.push(`${page.url()}: ${m.text()}`); });
  const pages: [string, string, string][] = [
    ["overview", "/", "Overview"], ["library", "/datasets", "Dataset Library"],
    ["explorer", `/datasets/${id}`, `e2e-pages-${RUN}.csv`], ["profiling", `/datasets/${id}/profile`, "Profiling"],
    ["studio", `/validate?dataset=${id}`, "Validation Studio"], ["jobs", "/jobs", "Validation jobs"],
    ["report", `/jobs/${job}`, "Quality report"], ["issues", `/jobs/${job}/issues`, "Issue explorer"],
    ["schema", "/schema", "Schema Monitor"], ["performance", "/performance", "Performance Center"],
  ];
  for (const [key, path, heading] of pages) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(heading);
    await page.waitForLoadState("networkidle");
    await expect(page.getByRole("alert")).toHaveCount(0);
    if (key === "overview" || key === "profiling" || key === "report") {
      await expect(page.locator(".recharts-surface").first()).toBeVisible();
    }
    if (key === "performance") await expect(page.getByRole("row").filter({ hasText: /^parquet/i }).first()).toContainText("pass");
    await page.screenshot({ path: info.outputPath(`${key}.png`), fullPage: true });
  }
  expect(problems).toEqual([]);
});
