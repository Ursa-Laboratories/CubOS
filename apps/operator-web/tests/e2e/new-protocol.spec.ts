import { expect, test } from "@playwright/test";
import { parse } from "yaml";
import { installApiMocks } from "./apiMocks";

for (const savedFile of [null, "notes.yaml"]) {
  test(`New clears a ${savedFile ? "saved" : "never-saved"} protocol after confirmation`, async ({ page }) => {
    const state = await installApiMocks(page);
    await page.route("**/api/v1/deck/cub_deck.yaml", route => route.fulfill({ json: {
      filename: "cub_deck.yaml", labware: [],
    } }));
    await page.route("**/api/v1/protocol/configs", route => route.fulfill({ json: ["notes.yaml"] }));
    await page.route("**/api/v1/protocol/notes.yaml", route => route.fulfill({ json: {
      filename: "notes.yaml", steps: [{ command: "pause", args: { message: "Saved note" } }],
    } }));
    await page.route("**/api/v1/protocol/commands", route => route.fulfill({ json: [{
      name: "pause", description: "Pause with a message",
      args: [{ name: "message", type: "str", required: false, default: null }],
    }] }));
    await page.addInitScript(protocolFile => {
      localStorage.setItem("cubos-workspace:/data/cubos-configs", JSON.stringify({
        activeTab: "Protocol", gantryFile: "cub.yaml", deckFile: "cub_deck.yaml", protocolFile,
      }));
    }, savedFile);
    await page.goto("/");
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue(savedFile ?? "");

    await page.getByRole("button", { name: "Edit raw YAML", exact: true }).click();
    await page.getByLabel("Raw YAML").fill("positions:\n  draft_marker: [1, 2, 3]\nprotocol:\n  - pause:\n      message: Draft note\n");
    await page.getByRole("button", { name: "Apply to form", exact: true }).click();
    await page.getByLabel("Save as filename").fill("draft_notes");

    await page.getByRole("button", { name: "New", exact: true }).click();
    const confirmation = page.getByRole("alertdialog", { name: "Discard changes?" });
    await confirmation.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByLabel("Raw YAML")).toContainText("Draft note");
    await expect(page.getByLabel("Save as filename")).toHaveValue("draft_notes");

    await page.getByRole("button", { name: "New", exact: true }).click();
    await confirmation.getByRole("button", { name: "Discard", exact: true }).click();
    await expect(page.getByText("Load a protocol or add steps.", { exact: true })).toBeVisible();
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue("");
    await expect(page.getByLabel("Save as filename")).toHaveValue("");
    await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
    await page.getByRole("button", { name: "Edit raw YAML", exact: true }).click();
    expect(parse(await page.getByLabel("Raw YAML").inputValue())).toEqual({ protocol: [] });

    await page.getByRole("button", { name: "Gantry", exact: true }).click();
    await page.getByRole("button", { name: "Protocol", exact: true }).click();
    await expect(page.getByText("Load a protocol or add steps.", { exact: true })).toBeVisible();
    expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
  });
}
