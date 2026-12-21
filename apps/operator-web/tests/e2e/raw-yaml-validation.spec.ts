import { expect, test } from "@playwright/test";
import { parse, stringify } from "yaml";
import { installApiMocks } from "./apiMocks";

for (const width of [320, 390, 1440]) {
  test(`raw YAML errors remain readable and accessible at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const state = await installApiMocks(page);
    await page.goto("/");
    await page.getByRole("button", { name: "Deck", exact: true }).click();
    await page.getByRole("button", { name: "Edit raw YAML", exact: true }).click();
    const yaml = page.getByLabel("Raw YAML");
    const apply = page.getByRole("button", { name: "Apply to form", exact: true });
    const key = "water".repeat(30);
    const invalidYaml = `labware:\n  ${key}: {}\n  ${key}: {}\n`;
    await yaml.fill(invalidYaml);
    await yaml.press("Tab");
    await expect(apply).toBeFocused();
    await page.keyboard.press("Enter");

    const parserError = page.getByText("Map keys must be unique", { exact: false });
    await expect(parserError).toBeVisible();
    const dimensions = await parserError.evaluate(el => ({
      visible: el.clientWidth, content: el.scrollWidth,
    }));
    expect.soft(dimensions.content).toBeLessThanOrEqual(dimensions.visible);
    await expect.soft(parserError).toHaveRole("alert");
    await expect.soft(yaml).toHaveAttribute("aria-invalid", "true");
    await expect.soft(yaml).toHaveAccessibleDescription(/Map keys must be unique/);
    await expect(yaml).toHaveValue(invalidYaml);
    await expect(apply).toBeFocused();

    await page.keyboard.press("Shift+Tab");
    await expect(yaml).toBeFocused();
    await yaml.fill("labware: []\n");
    await expect(parserError).toHaveCount(0);
    await expect(yaml).not.toHaveAttribute("aria-invalid", "true");
    await expect(yaml).not.toHaveAttribute("aria-describedby");
    await yaml.press("Tab");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert")).toHaveText("`labware:` must be a mapping of deck keys.");
    await expect(yaml).toHaveAccessibleDescription("`labware:` must be a mapping of deck keys.");

    await page.getByRole("button", { name: "Reload from form", exact: true }).click();
    expect(parse(await yaml.inputValue())).toEqual({ labware: {} });
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(yaml).not.toHaveAttribute("aria-invalid", "true");
    await expect(yaml).not.toHaveAttribute("aria-describedby");

    await yaml.fill(stringify({ labware: { water: {
      type: "vial", name: "Water vial", height: 20, diameter: 10,
      location: { x: 1, y: 2, z: 3 }, capacity_ul: 1000, working_volume_ul: 900,
    } } }));
    await apply.click();
    await expect(page.getByLabel(/Component ID/)).toHaveValue("Water vial");
    await expect(page.getByText("Unsaved changes.", { exact: true })).toBeVisible();
    await expect(yaml).not.toHaveAttribute("aria-invalid", "true");
    expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
  });
}
