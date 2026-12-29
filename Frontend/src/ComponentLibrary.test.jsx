import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComponentLibrary from "./ComponentLibrary.jsx";
import { saveBlob } from "./files.js";

vi.mock("./files.js", () => ({ saveBlob: vi.fn() }));

const STATS = {
  files: 6387, components: 5649, approved: 4000, code: 3000,
  types: [{ value: "CODE", count: 3000 }, { value: "DOCUMENT", count: 2000 }],
  statuses: [{ value: "APPROVED", count: 5000 }],
  modules: [{ value: "AP", count: 700 }],
};
const RESULT = {
  id: 1, component_id: 10, comp_name: "PO Extract", file_name: "po_extract.sql", attachment_type: "CODE",
  comp_type: "Report", module: "PO", comp_status: "APPROVED", blob_bytes: 2048, snippet: "select \u0002extract\u0003 <b>x</b>",
};
const FILE = {
  ...RESULT, comp_description: "Extracts POs.", comp_keywords: "po; extract", extract_status: "ok",
  preview: "select '<img src=x>'\nfrom dual", preview_truncated: true,
  other_files: [{ id: 2, file_name: "Guide.docx", attachment_type: "DOCUMENT", blob_bytes: 5000 }],
};
const reply = (body, status = 200) =>
  Promise.resolve({ ok: status < 400, status, json: async () => body, blob: async () => new Blob(["x"]) });

let calls;
let answers;
beforeEach(() => {
  calls = [];
  answers = {
    "/api/components/stats": () => reply(STATS),
    "/api/components/search": () => reply({ results: [RESULT], total: 40, mode: "AND", terms: null, note: null }),
    "/api/components/files/1": () => reply(FILE),
    "/api/components/files/2": () => reply({ ...FILE, id: 2, file_name: "Guide.docx", preview: "Plain text", other_files: [] }),
    "/api/components/files/1/download": () => reply({}),
    "/api/components/10/zip": () => reply({}),
  };
  vi.stubGlobal("fetch", (url) => {
    calls.push(url);
    return answers[url.split("?")[0]]();
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

const searches = () => calls.filter((c) => c.includes("/search")).map((c) => Object.fromEntries(new URLSearchParams(c.split("?")[1])));

async function search(user, text = "extract") {
  await user.type(await screen.findByRole("searchbox", { name: "Search components" }), `${text}{Enter}`);
  return screen.findByRole("button", { name: /PO Extract/ });
}

describe("Component library", () => {
  it("searches, marks the words and pages", async () => {
    const user = userEvent.setup();
    render(<ComponentLibrary onAuthRequired={() => {}} />);
    const totals = await screen.findByLabelText("Library size");
    expect(totals).toHaveTextContent("Components5,649");
    expect(totals).toHaveTextContent("Approved for reuse4,00071%");
    const card = await search(user);
    expect(within(card).getByText("extract").tagName).toBe("MARK");
    expect(card).toHaveTextContent("<b>x</b>"); // shown as text
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2 of 3")).toBeInTheDocument();
    expect(searches().map((s) => s.page)).toEqual(["1", "2"]);
  });

  it("filters, from page 1, and clears the filters", async () => {
    const user = userEvent.setup();
    render(<ComponentLibrary onAuthRequired={() => {}} />);
    await search(user);
    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: /^Code/ }));
    await user.selectOptions(screen.getByLabelText("Module"), "AP");
    await waitFor(() => expect(searches().at(-1)).toMatchObject({ q: "extract", type: "CODE", module: "AP", page: "1" }));
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(searches().at(-1)).not.toHaveProperty("type"));
  });

  it("opens a component, its other files and downloads", async () => {
    const user = userEvent.setup();
    render(<ComponentLibrary onAuthRequired={() => {}} />);
    await user.click(await search(user));
    const detail = await screen.findByRole("article", { name: "Component details" });
    expect(await within(detail).findByText("Approved for reuse")).toBeInTheDocument();
    expect(within(detail).getByRole("region", { name: "File contents" })).toHaveTextContent("<img src=x>");
    expect(detail.querySelector("img")).toBeNull();
    await user.click(within(detail).getByRole("button", { name: /Download file/ }));
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(expect.anything(), "po_extract.sql"));
    await user.click(within(detail).getByRole("button", { name: "Download all 2 files as ZIP" }));
    await waitFor(() => expect(saveBlob).toHaveBeenCalledWith(expect.anything(), "component_10_files.zip"));
    await user.click(within(detail).getByRole("button", { name: "Other files (1)" }));
    await user.click(within(detail).getByRole("button", { name: "View Guide.docx" }));
    expect(await within(detail).findByText("Plain text")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("article")).not.toBeInTheDocument();
  });

  it("shows problems", async () => {
    answers["/api/components/files/1/download"] = () => reply({ detail: "Could not connect to the database (ORA-12541)." }, 503);
    const user = userEvent.setup();
    const { unmount } = render(<ComponentLibrary onAuthRequired={() => {}} />);
    await user.click(await search(user));
    await user.click(await screen.findByRole("button", { name: /Download file/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("ORA-12541");
    unmount();
    answers["/api/components/stats"] = () => reply({ detail: "The component library is being prepared." }, 503);
    render(<ComponentLibrary onAuthRequired={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("being prepared");
  });

  it("asks to sign in again when the session has ended", async () => {
    answers["/api/components/stats"] = () => reply({}, 401);
    const onAuthRequired = vi.fn();
    render(<ComponentLibrary onAuthRequired={onAuthRequired} />);
    await waitFor(() => expect(onAuthRequired).toHaveBeenCalled());
  });
});
