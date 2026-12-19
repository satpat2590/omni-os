import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { createTauriPlatformBridge, setPlatformForTest } from "../platform";
import { UpdateBanner, useDesktopUpdate } from "./UpdateBanner";

function Harness() {
  return <UpdateBanner update={useDesktopUpdate()} />;
}

function desktop(handlers: Record<string, (args?: unknown) => unknown>) {
  const invoke = vi.fn(async (cmd: string, args?: unknown) => {
    const handler = handlers[cmd];
    if (!handler) throw new Error(`Unexpected command: ${cmd}`);
    return handler(args);
  });
  setPlatformForTest(createTauriPlatformBridge(invoke as never));
  return invoke;
}

afterEach(() => setPlatformForTest(null));

it("offers a newer signed build on desktop and installs it", async () => {
  const invoke = desktop({
    updater_check: () => ({
      configured: true,
      current_version: "0.0.12",
      available: { version: "0.0.13", notes: null, date: null },
    }),
    updater_install: () => undefined,
  });
  render(<Harness />);
  expect(await screen.findByText("Omni v0.0.13 is ready (you have v0.0.12).")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Restart to update" }));
  expect(invoke).toHaveBeenCalledWith("updater_install", undefined);
});

it("says why an install failed and lets the owner try again", async () => {
  desktop({
    updater_check: () => ({
      configured: true,
      current_version: "0.0.12",
      available: { version: "0.0.13", notes: null, date: null },
    }),
    updater_install: () => Promise.reject("Could not install the update: signature mismatch"),
  });
  render(<Harness />);
  await userEvent.click(await screen.findByRole("button", { name: "Restart to update" }));
  expect(
    await screen.findByText(/didn't install: Could not install the update: signature mismatch/),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
});

it("stays hidden when the app is up to date, when the build can't update, or after Later", async () => {
  desktop({ updater_check: () => ({ configured: true, current_version: "0.0.13", available: null }) });
  const { unmount } = render(<Harness />);
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  unmount();

  desktop({
    updater_check: () => ({
      configured: false,
      current_version: "0.0.12",
      available: { version: "0.0.13", notes: null, date: null },
    }),
  });
  const second = render(<Harness />);
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
  second.unmount();

  desktop({
    updater_check: () => ({
      configured: true,
      current_version: "0.0.12",
      available: { version: "0.0.13", notes: null, date: null },
    }),
  });
  render(<Harness />);
  await userEvent.click(await screen.findByRole("button", { name: "Later" }));
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

it("never checks from the web app, and a failed check stays quiet", async () => {
  render(<Harness />);
  expect(screen.queryByRole("status")).not.toBeInTheDocument();

  desktop({ updater_check: () => Promise.reject("offline") });
  render(<Harness />);
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
});
