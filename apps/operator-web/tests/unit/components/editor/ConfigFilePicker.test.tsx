import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import ConfigFilePicker from "../../../../src/components/editor/ConfigFilePicker";

describe("config list feedback", () => {
  it("distinguishes a pending list from an empty directory", () => {
    const props = { kind: "Gantry", configs: [], selectedFile: null, onSelectFile: vi.fn() };
    const { rerender } = render(<ConfigFilePicker {...props} listStatus={{ loading: true, error: null, onRetry: vi.fn() }} />);
    const picker = screen.getByRole("combobox", { name: "Gantry config" });
    expect(screen.getByRole("status")).toHaveTextContent("Loading gantry configs");
    expect(picker).toBeDisabled();
    expect(picker).toHaveAttribute("aria-busy", "true");
    expect(picker).not.toHaveTextContent("No configs found");
    rerender(<ConfigFilePicker {...props} listStatus={{ loading: false, error: null, onRetry: vi.fn() }} />);
    expect(picker).toHaveTextContent("No configs found");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Retry/ })).not.toBeInTheDocument();
  });

  it("reports a failed refresh without removing cached files or changing selection", async () => {
    const onRetry = vi.fn();
    const onSelectFile = vi.fn();
    const user = userEvent.setup();
    const props = { kind: "Deck", configs: ["current.yaml", "other.yaml"], selectedFile: "current.yaml", onSelectFile };
    const { rerender } = render(<ConfigFilePicker {...props} listStatus={{ loading: false, error: "503: Unavailable", onRetry }} />);
    const picker = screen.getByRole("combobox", { name: "Deck config" });
    expect(picker).toHaveValue("current.yaml");
    expect(picker).toBeEnabled();
    expect(picker).toHaveAccessibleDescription("Could not load deck configs: 503: Unavailable");
    expect(screen.getByRole("alert")).toHaveTextContent("503: Unavailable");
    await user.click(screen.getByRole("button", { name: "Retry deck configs" }));
    expect(onRetry).toHaveBeenCalledOnce();
    expect(onSelectFile).not.toHaveBeenCalled();
    rerender(<ConfigFilePicker {...props} listStatus={{ loading: true, error: "503: Unavailable", onRetry }} />);
    expect(screen.getByRole("button", { name: "Retry deck configs" })).toBeDisabled();
    expect(picker).toHaveValue("current.yaml");
    await user.selectOptions(picker, "other.yaml");
    expect(onSelectFile).toHaveBeenCalledWith("other.yaml");
  });

  it("does not move focus after retry when the user has moved to another control", async () => {
    const user = userEvent.setup();
    const props = { kind: "Protocol", configs: [], selectedFile: null, onSelectFile: vi.fn(), onNew: vi.fn() };
    const onRetry = vi.fn();
    const { rerender } = render(<ConfigFilePicker {...props} listStatus={{ loading: false, error: "Unavailable", onRetry }} />);
    await user.click(screen.getByRole("button", { name: "Retry protocol configs" }));
    rerender(<ConfigFilePicker {...props} listStatus={{ loading: true, error: null, onRetry }} />);
    const newButton = screen.getByRole("button", { name: "New" });
    await user.click(newButton);
    rerender(<ConfigFilePicker {...props} configs={["recovered.yaml"]} listStatus={{ loading: false, error: null, onRetry }} />);
    expect(newButton).toHaveFocus();
  });
});
