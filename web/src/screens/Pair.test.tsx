import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { suggestedBridge } from "../store/connection";
import { Pair } from "./Pair";

afterEach(() => vi.unstubAllGlobals());

it("pairs with a code and hands back the connection", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          JSON.stringify({
            connection_id: "c",
            name: "app",
            permissions: ["read"],
            credential: "k",
            rest_base: "",
          }),
          { status: 201 },
        ),
    ),
  );
  const onPaired = vi.fn();
  render(<Pair suggested="" onPaired={onPaired} />);
  await userEvent.type(screen.getByLabelText("Bridge address"), "bridge.local:8766");
  await userEvent.type(screen.getByLabelText("Pairing code"), "abcde-fghjk");
  await userEvent.click(screen.getByRole("button", { name: "Pair this device" }));
  expect(onPaired).toHaveBeenCalledWith(
    expect.objectContaining({ bridge: "https://bridge.local:8766", credential: "k" }),
  );
});

it("shows the bridge's refusal", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ error: "That pairing code is wrong" }), { status: 400 })),
  );
  render(<Pair suggested="https://bridge.local" onPaired={() => {}} />);
  await userEvent.type(screen.getByLabelText("Pairing code"), "zzzzz-zzzzz");
  await userEvent.click(screen.getByRole("button", { name: "Pair this device" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That pairing code is wrong");
});

it("suggests the bridge that served the app", () => {
  expect(suggestedBridge({ origin: "https://b.local:8766", pathname: "/app/", protocol: "https:" })).toBe(
    "https://b.local:8766",
  );
  expect(suggestedBridge({ origin: "http://localhost:5173", pathname: "/", protocol: "http:" })).toBe("");
  expect(suggestedBridge({ origin: "tauri://localhost", pathname: "/app/", protocol: "tauri:" })).toBe("");
});
