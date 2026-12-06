import { expect, test } from "@playwright/test";
import { installApiMocks } from "./apiMocks";

for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  test(`directory backdrop dismissal restores keyboard navigation at ${viewport.width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport);
    const state = await installApiMocks(page);
    let browseRequests = 0;
    await page.route("**/api/v1/settings/browse", (route) => {
      browseRequests += 1;
      return route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "No display" }),
      });
    });
    await page.goto("/");
    await expect(page.getByTitle("/data/cubos-configs")).toHaveValue("/data/cubos-configs");

    const browse = page.getByRole("button", { name: "Browse", exact: true });
    await browse.click();
    const dialog = page.getByRole("dialog", { name: "Select config directory" });
    const input = dialog.getByRole("textbox", { name: "Config directory path" });
    await expect(input).toBeFocused();
    await input.fill("/data/unsaved-directory");
    await dialog.getByRole("heading", { name: "Select config directory" }).click();
    await expect(dialog).toBeVisible();
    await input.click();
    await page.screenshot({ path: testInfo.outputPath("directory-open.png") });

    await page.mouse.click(12, 12);
    await expect(dialog).not.toBeVisible();
    await page.screenshot({ path: testInfo.outputPath("directory-dismissed.png") });
    await expect(browse).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(input).toBeFocused();
    await expect(input).toHaveValue("/data/cubos-configs");
    await page.screenshot({ path: testInfo.outputPath("directory-reopened.png") });
    await page.keyboard.press("Escape");
    await expect(browse).toBeFocused();
    expect(browseRequests).toBe(2);
    expect(state.requests.filter((request) => request.method !== "GET")).toEqual([]);
  });
}
