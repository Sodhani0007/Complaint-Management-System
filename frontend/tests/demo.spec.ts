import { expect, test } from "@playwright/test";

test("demo login, sample review, save, reopen, and logout", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Every complaint deserves a clear next step." })).toBeVisible();
  await page.screenshot({ path: "test-results/demo-desktop.png", fullPage: true });
  await page.getByRole("button", { name: "Enter demo", exact: true }).click();
  await expect(page.getByText("Live AI is unavailable", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Load synthetic sample (no AI call)", exact: true }).click();
  await page.getByRole("button", { name: "Save Complaint" }).click();
  const saved = page.getByText(/Complaint #\d+ saved successfully\./);
  await expect(saved).toBeVisible();
  const id = (await saved.innerText()).match(/#(\d+)/)![1];
  await page.getByRole("button", { name: "Saved complaints", exact: true }).click();
  const trigger = page.getByRole("button", { name: new RegExp(`Complaint #${id} ·`) });
  await expect(trigger).toBeVisible();
  // Hold the detail GET open to confirm the modal opens immediately from list data.
  let detailCompleted = false;
  let releaseDetail!: () => void;
  let resolveRouteDone!: () => void;
  const detailGate = new Promise<void>((resolve) => { releaseDetail = resolve; });
  const detailRouteDone = new Promise<void>((resolve) => { resolveRouteDone = resolve; });
  await page.route(`**/api/v1/complaints/${id}`, async (route) => {
    await detailGate;
    await route.continue();
    detailCompleted = true;
    resolveRouteDone();
  });
  await trigger.click();
  const detail = page.getByRole("dialog", { name: `Complaint #${id}` });
  await expect(detail.getByRole("heading", { name: `Complaint #${id}`, exact: true })).toBeVisible();
  expect(detailCompleted).toBe(false);
  releaseDetail();
  await detailRouteDone;
  await page.unroute(`**/api/v1/complaints/${id}`);
  // Seeded batch already has a complaint, so Low escalates to Medium.
  await expect(detail.getByText("Priority: Medium", { exact: true })).toBeVisible();
  await expect(detail.getByText("Shared public demo accounts cannot change saved complaint lifecycle states", { exact: false })).toBeVisible();
  // Verify keyboard focus containment (Tab / Shift+Tab stay inside modal).
  const closeBtn = detail.getByRole("button", { name: "Close complaint details" });
  await expect(closeBtn).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  expect(await detail.evaluate((el) => el.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Tab");
  expect(await detail.evaluate((el) => el.contains(document.activeElement))).toBe(true);
  await page.screenshot({ path: "test-results/demo-inbox.png", fullPage: true });
  await page.keyboard.press("Escape");
  await expect(detail).toBeHidden();
  await expect(trigger).toBeFocused();
  // Verify search and filter toolbar narrows results and resets cleanly.
  const search = page.getByRole("searchbox", { name: "Search" });
  await search.fill(id);
  await expect(page.getByText("Showing 1–1 of 1 complaint")).toBeVisible();
  await page.getByRole("button", { name: "Reset filters" }).click();
  await expect(search).toHaveValue("");
  // Verify responsive modal presentation fits mobile viewport.
  await page.setViewportSize({ width: 390, height: 844 });
  await trigger.click();
  await expect(detail).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/demo-modal-mobile.png", fullPage: false });
  await page.getByRole("button", { name: "Close complaint details" }).click();
  await expect(detail).toBeHidden();
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page.getByRole("button", { name: "Enter demo", exact: true })).toBeVisible();
  await expect.poll(async () => (await page.request.get("/api/v1/complaints")).status()).toBe(401);
});

test("mobile landing fits the viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Enter demo", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/demo-mobile.png", fullPage: true });
});
