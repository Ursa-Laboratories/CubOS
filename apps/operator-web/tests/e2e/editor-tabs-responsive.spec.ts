import { expect, test } from "@playwright/test";
import { installApiMocks } from "./apiMocks";

for (const width of [320, 390, 768, 1440]) {
  for (const loaded of [false, true]) {
    test(`editor tabs stay fully visible at ${width}px with ${loaded ? "long filenames" : "no configs loaded"}`, async ({ page }, testInfo) => {
      await page.setViewportSize({ width, height: 900 });
      const state = await installApiMocks(page);
      const errors: string[] = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const filenames = {
        gantry: "synthetic_operator_audit_gantry_configuration_with_a_long_name.yaml",
        deck: "synthetic_operator_audit_deck_configuration_with_a_long_name.yaml",
        protocol: "synthetic_operator_audit_protocol_configuration_with_a_long_name.yaml",
      };
      const fixtures = {
        gantry: {
          config: {
            serial_port: "synthetic-disconnected",
            gantry_type: "cub_xl",
            cnc: { factory_z_travel_mm: 80, calibration_block_height_mm: 35, y_axis_motion: "head", safe_z: 80 },
            working_volume: { x_min: 0, x_max: 300, y_min: 0, y_max: 200, z_min: 0, z_max: 80 },
            grbl_settings: {},
            instruments: {},
          },
        },
        deck: { labware: [] },
        protocol: { positions: null, steps: [] },
      };
      for (const kind of ["gantry", "deck", "protocol"] as const) {
        await page.route(`**/api/v1/${kind}/configs`, (route) => route.fulfill({ json: [filenames[kind]] }));
        await page.route(`**/api/v1/${kind}/${filenames[kind]}`, (route) => route.fulfill({
          json: { filename: filenames[kind], ...fixtures[kind] },
        }));
      }
      await page.goto("/");
      const editor = page.locator(".operator-editor");
      if (loaded) {
        for (const kind of ["gantry", "deck", "protocol"] as const) {
          const label = kind[0].toUpperCase() + kind.slice(1);
          await page.getByRole("button", { name: label, exact: true }).click();
          await page.getByLabel(`${label} config`, { exact: true }).selectOption(filenames[kind]);
          await expect(page.getByRole("button", { name: label, exact: true })).toContainText(filenames[kind]);
        }
        await page.getByRole("button", { name: "Gantry", exact: true }).click();
      }
      await editor.evaluate((element) => { element.scrollLeft = 0; element.scrollTop = 0; });
      await page.screenshot({ path: testInfo.outputPath("editor-tabs.png") });
      const editorBox = await editor.boundingBox();
      if (!editorBox) throw new Error("Editor is missing");
      for (const label of ["Gantry", "Deck", "Protocol"]) {
        const button = page.getByRole("button", { name: label, exact: true });
        const box = await button.boundingBox();
        if (!box) throw new Error(`${label} tab is missing`);
        expect.soft(box.x, `${label} left edge`).toBeGreaterThanOrEqual(editorBox.x);
        expect.soft(box.x + box.width, `${label} right edge`).toBeLessThanOrEqual(editorBox.x + editorBox.width);
        await expect.soft(button).toBeInViewport({ ratio: 1 });
      }
      const gantry = page.getByRole("button", { name: "Gantry", exact: true });
      await gantry.focus();
      await page.keyboard.press("Tab");
      await expect(page.getByRole("button", { name: "Deck", exact: true })).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page.getByLabel("Deck config", { exact: true })).toBeVisible();
      await page.keyboard.press("Tab");
      await expect(page.getByRole("button", { name: "Protocol", exact: true })).toBeFocused();
      await page.keyboard.press("Space");
      if (loaded) {
        await expect(page.getByLabel("Protocol config", { exact: true })).toBeVisible();
      } else {
        await expect(page.getByText("Please load Gantry, Deck configs first.")).toBeVisible();
      }
      await page.keyboard.press("Shift+Tab");
      await page.keyboard.press("Shift+Tab");
      await expect(gantry).toBeFocused();
      expect(await editor.evaluate((element) => element.scrollLeft)).toBe(0);
      expect(errors).toEqual([]);
      expect(state.requests.filter((request) => request.method !== "GET")).toEqual(loaded
        ? [{ method: "PUT", path: "/deck/cub_deck.yaml", body: { labware: {} } }]
        : []);
    });
  }
}
