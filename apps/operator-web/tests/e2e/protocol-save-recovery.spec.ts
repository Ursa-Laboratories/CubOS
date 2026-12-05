import { expect, test } from "@playwright/test";
import { parse } from "yaml";
import type { ProtocolConfig } from "../../src/types";
import { installApiMocks } from "./apiMocks";

for (const status of [400, 503]) {
  test(`protocol save-as preserves the draft after cancellation and HTTP ${status}`, async ({ page }) => {
    const state = await installApiMocks(page);
    const original: ProtocolConfig = { protocol: [{ command: "pause", args: { message: "Original note" } }] };
    const draft: ProtocolConfig = {
      positions: { draft_marker: [1.25, 2.5, 3.75] },
      protocol: [{ command: "pause", args: { message: "Draft note" } }],
    };
    let saved = original;
    const writes: unknown[] = [];
    const apiWrites: string[] = [];
    page.on("request", request => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/v1/") && request.method() !== "GET") {
        apiWrites.push(`${request.method()} ${path}`);
      }
    });
    await page.route("**/api/v1/deck/cub_deck.yaml", route => route.fulfill({ json: {
      filename: "cub_deck.yaml", labware: [],
    } }));
    await page.route("**/api/v1/protocol/configs", route => route.fulfill({ json: ["notes.yaml", "copy.yaml"] }));
    await page.route("**/api/v1/protocol/commands", route => route.fulfill({ json: [{
      name: "pause", description: "Pause with a message",
      args: [{ name: "message", type: "str", required: false, default: null }],
    }] }));
    await page.route("**/api/v1/protocol/notes.yaml", route => route.fulfill({ json: {
      filename: "notes.yaml", steps: original.protocol,
    } }));
    await page.route("**/api/v1/protocol/copy.yaml", async route => {
      if (route.request().method() === "PUT") {
        writes.push(route.request().postDataJSON());
        if (writes.length === 1) {
          return route.fulfill({ status, json: { detail: "Synthetic save failure" } });
        }
        saved = route.request().postDataJSON() as ProtocolConfig;
      }
      return route.fulfill({ json: { filename: "copy.yaml", steps: saved.protocol, positions: saved.positions } });
    });
    await page.addInitScript(() => {
      const key = "cubos-workspace:/data/cubos-configs";
      if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify({
        activeTab: "Protocol", gantryFile: "cub.yaml", deckFile: "cub_deck.yaml", protocolFile: "notes.yaml",
      }));
    });
    await page.goto("/");
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue("notes.yaml");
    await page.getByRole("button", { name: "Edit raw YAML", exact: true }).click();
    await page.getByLabel("Raw YAML").fill("positions:\n  draft_marker: [1.25, 2.5, 3.75]\nprotocol:\n  - pause:\n      message: Draft note\n");
    await page.getByRole("button", { name: "Apply to form", exact: true }).click();
    await page.getByLabel("Save as filename").fill("copy");

    const save = page.getByRole("button", { name: "Save", exact: true });
    const confirmation = page.getByRole("alertdialog", { name: "Overwrite file?" });
    await save.click();
    await confirmation.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(confirmation).not.toBeVisible();
    await expect(page.getByLabel("Save as filename")).toHaveValue("copy");
    expect(apiWrites).toEqual([]);

    await save.click();
    await confirmation.getByRole("button", { name: "Overwrite", exact: true }).click();
    await expect(page.getByText(/Save failed:.*Synthetic save failure/)).toBeVisible();
    await expect(save).toBeEnabled();
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue("notes.yaml");
    await expect(page.getByLabel("Save as filename")).toHaveValue("copy");
    await expect(page.getByText("Unsaved changes.", { exact: true })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Saved copy.yaml" })).toHaveCount(0);
    await page.getByRole("button", { name: "Reload from form", exact: true }).click();
    expect(parse(await page.getByLabel("Raw YAML").inputValue())).toEqual({
      positions: draft.positions, protocol: [{ pause: { message: "Draft note" } }],
    });
    expect(saved).toEqual(original);
    expect(writes).toEqual([draft]);

    await save.click();
    await expect(confirmation).toBeVisible();
    await confirmation.getByRole("button", { name: "Overwrite", exact: true }).click();
    await expect(page.getByRole("status").filter({ hasText: "Saved copy.yaml" })).toBeVisible();
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue("copy.yaml");
    await expect(page.getByLabel("Save as filename")).toHaveValue("");
    await expect(page.getByText(/Save failed:/)).toHaveCount(0);
    await expect(page.getByText("Unsaved changes.", { exact: true })).toHaveCount(0);
    expect(writes).toEqual([draft, draft]);

    await page.reload();
    await expect(page.getByLabel("Protocol config", { exact: true })).toHaveValue("copy.yaml");
    await page.getByRole("button", { name: "Edit raw YAML", exact: true }).click();
    expect(parse(await page.getByLabel("Raw YAML").inputValue())).toEqual({
      positions: draft.positions, protocol: [{ pause: { message: "Draft note" } }],
    });
    expect(apiWrites).toEqual(["PUT /api/v1/protocol/copy.yaml", "PUT /api/v1/protocol/copy.yaml"]);
    expect(state.requests.filter(request => request.method !== "GET")).toEqual([]);
  });
}
