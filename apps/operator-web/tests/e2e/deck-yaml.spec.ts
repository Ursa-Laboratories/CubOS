import { expect, test } from "@playwright/test";
import { stringify } from "yaml";
import { installApiMocks } from "./apiMocks";

test("incomplete vial YAML leaves the deck editable and the draft recoverable", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await installApiMocks(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Deck", exact: true }).click();
  await page.getByRole("button", { name: "Edit raw YAML" }).click();
  const yaml = page.getByLabel("Raw YAML");
  const vial = { type: "vial", name: "Water", height: 20, diameter: 10, capacity_ul: 1000, working_volume_ul: 900 };
  const draft = stringify({ labware: { water: vial } });
  await yaml.fill(draft);
  await yaml.press("Tab");
  await page.keyboard.press("Enter");
  await expect(yaml).toHaveAccessibleDescription(/water.*location/);
  await expect(yaml).toHaveValue(draft);
  await expect(page.getByText("Unsaved changes.", { exact: true })).toHaveCount(0);
  await page.keyboard.press("Shift+Tab");
  await expect(yaml).toBeFocused();
  const location = { x: 0, y: 2, z: -3 };
  for (const [entry, error] of [
    [null, /water.*mapping/],
    [{ type: "vial", location }, /water.*name/],
    [{ ...vial, location: { x: 1, y: 2 } }, /water.*location/],
    [{ ...vial, location: { ...location, y: Infinity } }, /water.*location/],
  ] as const) {
    await yaml.fill(stringify({ labware: { water: entry } }));
    await page.getByRole("button", { name: "Apply to form" }).click();
    await expect(yaml).toHaveAccessibleDescription(error);
  }

  await yaml.fill(stringify({ labware: { water: { ...vial, location } } }));
  await page.getByRole("button", { name: "Apply to form" }).click();
  await expect(page.getByLabel(/Component ID/)).toHaveValue("Water");
  expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
});
