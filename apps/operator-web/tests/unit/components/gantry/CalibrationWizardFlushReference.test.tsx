import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import CalibrationWizard from "../../../../src/components/gantry/CalibrationWizard";
import type { GantryConfig, GantryPosition } from "../../../../src/types";

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
}

function flushReferenceConfig(): GantryConfig {
  return {
    serial_port: "/dev/ttyUSB0",
    gantry_type: "cub_xl",
    cnc: {
      factory_z_travel_mm: 80,
      calibration_block_height_mm: 0,
      y_axis_motion: "head",
      safe_z: 50,
    },
    working_volume: { x_min: 0, x_max: 400, y_min: 0, y_max: 300, z_min: 0, z_max: 50 },
    grbl_settings: {},
    instruments: {
      asmi: { type: "asmi", vendor: "vernier", offset_x: 0, offset_y: 0, depth: 0 },
    },
  };
}

function position(): GantryPosition {
  return {
    x: 0,
    y: 0,
    z: 0,
    work_x: 0,
    work_y: 0,
    work_z: 0,
    status: "Idle",
    connected: true,
    calibration_active: false,
  };
}

describe("CalibrationWizard with a reference flush with the deck", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sets the touch point to Z=0 and saves a 0 mm reference height", async () => {
    const user = userEvent.setup();
    const workCoordinateCalls: Array<Record<string, unknown>> = [];
    const finalizeCalls: Array<Record<string, unknown>> = [];
    const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = new URL(
        typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url,
        "http://localhost",
      );
      if (url.pathname === "/api/v1/gantry/calibration/prepare-origin") {
        return jsonResponse(position());
      }
      if (url.pathname === "/api/v1/gantry/position") {
        return jsonResponse({ ...position(), z: -50, work_z: -50 });
      }
      if (url.pathname === "/api/v1/gantry/work-coordinates" && init?.method === "POST") {
        workCoordinateCalls.push(JSON.parse(String(init.body)));
        return jsonResponse(position());
      }
      if (url.pathname === "/api/v1/gantry/calibration/finalize-origin" && init?.method === "POST") {
        finalizeCalls.push(JSON.parse(String(init.body)));
        return jsonResponse({
          origin_policy: "deck_origin",
          safe_z: 50,
          working_volume: { x_min: 0, x_max: 400, y_min: 0, y_max: 300, z_min: 0, z_max: 50 },
          position: { x: 400, y: 300, z: 50 },
          measured_volume: { x: 400, y: 300, z: 50 },
          max_travel: { x: 401, y: 301, z: 51 },
          z_calibration: { block_height: 0, z_min: 0, z_max: 50 },
          homing_pull_off_mm: 1,
        });
      }
      return jsonResponse({ status: "ok" });
    });
    vi.stubGlobal("fetch", fetchMock);
    const onSaveCalibrated = vi.fn<(filename: string, config: GantryConfig) => Promise<void>>(async () => undefined);

    render(
      <CalibrationWizard
        open
        onClose={() => undefined}
        gantry={{ filename: "cub_xl.yaml", config: flushReferenceConfig() }}
        position={position()}
        onSaveCalibrated={onSaveCalibrated}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Home gantry" }));
    expect(await screen.findByLabelText("Reference height (mm)")).toHaveValue("0");
    await user.click(screen.getByRole("button", { name: "Continue" }));
    await user.click(await screen.findByRole("button", { name: "Set origin" }));
    await user.click(await screen.findByRole("button", { name: "Save" }));

    await waitFor(() => expect(onSaveCalibrated).toHaveBeenCalledTimes(1));
    expect(workCoordinateCalls).toEqual([{ x: 0, y: 0, z: 0 }]);
    expect(finalizeCalls).toHaveLength(1);
    expect(finalizeCalls[0]).toMatchObject({ home_z: 0, block_touch_z: -50, block_height: 0, factory_z_travel: 80 });
    const saved = onSaveCalibrated.mock.calls[0][1];
    expect(saved.cnc.calibration_block_height_mm).toBe(0);
    expect(saved.working_volume).toEqual({ x_min: 0, x_max: 400, y_min: 0, y_max: 300, z_min: 0, z_max: 50 });
  });
});
