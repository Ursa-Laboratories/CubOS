import { expect, test, type Page } from "@playwright/test";
import { installApiMocks } from "./apiMocks";

const kinds = ["Gantry", "Deck", "Protocol"] as const;

async function openEditor(page: Page, kind: typeof kinds[number]) {
  await page.addInitScript((activeTab) => {
    localStorage.setItem("cubos-workspace:/data/cubos-configs", JSON.stringify({
      activeTab,
      gantryFile: activeTab === "Gantry" ? null : "cub.yaml",
      deckFile: activeTab === "Protocol" ? "cub_deck.yaml" : null,
      protocolFile: null,
    }));
  }, kind);
  await page.goto("/");
  await expect(page.getByLabel(`${kind} config`, { exact: true })).toBeVisible();
}

for (const kind of kinds) {
  for (const width of [320, 390, 1440]) {
    test(`${kind} config list failure can be retried by keyboard at ${width}px`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      const state = await installApiMocks(page);
      let recovered = false;
      let attempts = 0;
      let releaseRetry!: () => void;
      const retryResponse = new Promise<void>(resolve => { releaseRetry = resolve; });
      await page.route(`**/api/v1/${kind.toLowerCase()}/configs`, async route => {
        attempts += 1;
        if (recovered) await retryResponse;
        return route.fulfill(recovered
          ? { json: ["recovered.yaml"] }
          : { status: 503, json: { detail: "Config directory temporarily unavailable" } });
      });
      await openEditor(page, kind);
      await expect.poll(() => attempts).toBe(2);
      const error = page.getByRole("alert").filter({ hasText: `Could not load ${kind.toLowerCase()} configs` });
      await expect(error).toContainText("Config directory temporarily unavailable");
      await page.screenshot({ path: testInfo.outputPath("config-list-error.png") });
      const picker = page.getByLabel(`${kind} config`, { exact: true });
      await expect(picker).not.toContainText("No configs found");
      const retry = page.getByRole("button", { name: `Retry ${kind.toLowerCase()} configs`, exact: true });
      await retry.focus();
      await expect(retry).toBeInViewport();
      recovered = true;
      await page.keyboard.press("Enter");
      await expect(picker).toHaveAttribute("aria-busy", "true");
      await expect(retry).toHaveCount(0);
      await expect(page.getByRole("status")).toContainText(`Loading ${kind.toLowerCase()} configs`);
      await expect(picker).not.toContainText("No configs found");
      releaseRetry();
      await expect(picker).toContainText("recovered.yaml");
      await expect(error).toHaveCount(0);
      await expect(picker).toBeFocused();
      await page.screenshot({ path: testInfo.outputPath("config-list-recovered.png") });
      expect(attempts).toBe(3);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
      expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
    });
  }

  test(`${kind} distinguishes loading from an empty config directory`, async ({ page }) => {
    const state = await installApiMocks(page);
    let release!: () => void;
    const response = new Promise<void>(resolve => { release = resolve; });
    await page.route(`**/api/v1/${kind.toLowerCase()}/configs`, async route => {
      await response;
      return route.fulfill({ json: [] });
    });
    await openEditor(page, kind);
    const picker = page.getByLabel(`${kind} config`, { exact: true });
    await expect(page.getByRole("status")).toContainText(`Loading ${kind.toLowerCase()} configs`);
    await expect(picker).not.toContainText("No configs found");
    await expect(picker).toHaveAttribute("aria-busy", "true");
    release();
    await expect(picker).toContainText("No configs found");
    await expect(picker).toHaveAttribute("aria-busy", "false");
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Retry .* configs/ })).toHaveCount(0);
    expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
  });
}
