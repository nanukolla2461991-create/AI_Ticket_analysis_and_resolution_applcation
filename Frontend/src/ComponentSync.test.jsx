import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import ComponentSync from "./ComponentSync.jsx";

const OFF = { frequency: "off", time: "02:00", weekday: 0 };
const file = (n, name) => ({ id: `component-${n}`, file_name: name, component: `Component ${n}` });

function stateWith(lists = {}, more = {}) {
  const changes = { new: [], changed: [], missing: [], bytes: 5 * 1048576, ...lists };
  const count = (kind) => changes[kind].length;
  changes.counts = { new: count("new"), changed: count("changed"), missing: count("missing"), unchanged: 6000 };
  return {
    available: true, reason: null, running: false, progress: null, last: null, changes, source: "PMS_LIVE",
    schedule: OFF, next_run: null, history: [], ...more,
  };
}

function open(get, onPost = () => {}) {
  const reply = (body) => ({ ok: true, status: 200, json: async () => body });
  const fetch = vi.fn(async (url, options) => {
    if (options?.method) return reply(onPost(url, JSON.parse(options.body)) ?? {});
    return reply(get());
  });
  vi.stubGlobal("fetch", fetch);
  render(<ComponentSync onAuthRequired={() => {}} />);
  return fetch;
}

afterEach(() => vi.unstubAllGlobals());

describe("Component sync", () => {
  it("shows what is new and changed, and saves it on request", async () => {
    let state = stateWith({ new: [file(1, "po.sql")], changed: [file(2, "ap.docx")] });
    const posted = [];
    open(() => state, (url, body) => {
      posted.push([url, body]);
      state = stateWith({}, { last: { state: "ready", stored: 2, removed: 0, unchanged: 6000, finished_at: "2026-12-29T09:00:00+00:00" } });
    });
    expect(await screen.findByText("2 to save")).toBeInTheDocument();
    expect(screen.getByText("po.sql")).toBeInTheDocument();
    expect(screen.getByText("Component 2")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Synchronise now" }));
    expect(await screen.findByText("Up to date")).toBeInTheDocument();
    expect(posted).toEqual([["/api/components/sync", { remove: [] }]]);
    expect(screen.getByText(/2 saved, 0 removed/)).toBeInTheDocument();
  });

  it("removes files that are gone only when the box is ticked", async () => {
    const posted = [];
    open(() => stateWith({ missing: [file(7, "old.sql")] }), (_, body) => void posted.push(body));
    const button = await screen.findByRole("button", { name: "Synchronise now" });
    expect(button).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(button);
    expect(posted).toEqual([{ remove: ["component-7"] }]);
  });

  it("shows the progress of a run", async () => {
    open(() => stateWith({}, { changes: null, running: true, progress: { done: 30, total: 120 } }));
    expect(await screen.findByText(/30 of 120 files/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("value", "30");
    expect(screen.getByRole("button", { name: "Synchronising…" })).toBeDisabled();
  });

  it("explains why it is not available", async () => {
    open(() => stateWith({}, { changes: null, available: false, reason: "Could not connect to the database (ORA-12541)." }));
    expect(await screen.findByText(/ORA-12541/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Synchronise now" })).not.toBeInTheDocument();
  });

  it("saves its own schedule", async () => {
    const put = [];
    open(() => stateWith(), (url, body) => void put.push([url, body]));
    expect(await screen.findByText(/Saves new and changed components/)).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Repeat"), "daily");
    await userEvent.click(screen.getByRole("button", { name: "Save schedule" }));
    expect(put).toEqual([["/api/components/sync/schedule", { ...OFF, frequency: "daily" }]]);
  });

  it("limits a long list", async () => {
    open(() => stateWith({ new: Array.from({ length: 60 }, (_, i) => file(i, `f${i}.sql`)) }));
    expect(await screen.findByText("and 10 more")).toBeInTheDocument();
    expect(screen.queryByText("f55.sql")).not.toBeInTheDocument();
  });
});
