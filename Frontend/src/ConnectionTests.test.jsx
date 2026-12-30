import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import ConnectionTests from "./ConnectionTests.jsx";

const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });

function mockBackend(routes) {
  const fn = vi.fn(async (url) => routes[url]());
  vi.stubGlobal("fetch", fn);
  return fn;
}

const health = { "/api/health": () => reply({ status: "ok" }) };

describe("connection tests", () => {
  it("tests the backend at once and the database only when asked", async () => {
    const fetch = mockBackend({ ...health, "/api/database/status": () => reply({ connected: true, detail: "" }) });
    render(<ConnectionTests onAuthRequired={() => {}} />);
    await screen.findByRole("button", { name: "Backend: Connected" });
    expect(fetch).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: "Database: Not tested" }));
    await screen.findByRole("button", { name: "Database: Connected" });
  });

  it("shows why the database can't be reached", async () => {
    mockBackend({ ...health, "/api/database/status": () => reply({ connected: false, detail: "Could not connect (ORA-12541)." }) });
    render(<ConnectionTests onAuthRequired={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: /Database/ }));
    await screen.findByRole("button", { name: "Database: Not connected" });
    expect(screen.getByRole("status")).toHaveTextContent("ORA-12541");
  });

  it("shows when the backend is down, and can test again", async () => {
    let up = false;
    mockBackend({ "/api/health": () => { if (!up) throw new TypeError("network"); return reply({ status: "ok" }); } });
    render(<ConnectionTests onAuthRequired={() => {}} />);
    const button = await screen.findByRole("button", { name: "Backend: Not connected" });
    expect(screen.getByRole("status")).toHaveTextContent("Cannot reach the backend");
    up = true;
    await userEvent.click(button);
    await screen.findByRole("button", { name: "Backend: Connected" });
  });

  it("doesn't take another page for the backend", async () => {
    mockBackend({ "/api/health": () => reply(null) });
    render(<ConnectionTests onAuthRequired={() => {}} />);
    await screen.findByRole("button", { name: "Backend: Not connected" });
  });

  it("needs sign-in for the database", async () => {
    mockBackend({ ...health, "/api/database/status": () => reply({}, 401) });
    const onAuthRequired = vi.fn();
    const { rerender } = render(<ConnectionTests onAuthRequired={onAuthRequired} />);
    await screen.findByRole("button", { name: "Backend: Connected" });
    await userEvent.click(screen.getByRole("button", { name: /Database/ }));
    expect(onAuthRequired).toHaveBeenCalled();
    rerender(<ConnectionTests needsSignIn onAuthRequired={onAuthRequired} />);
    expect(screen.getByRole("button", { name: /Database/ })).toBeDisabled();
  });
});
