import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import App from "./App.jsx";

const RESULT = {
  file_name: "TICKETS.xlsx",
  sheet: "Sheet1",
  sheets: ["Sheet1", "Archive"],
  header_row: 1,
  headers: ["SUBJECT", "DESC", "Priority"],
  columns: { id: null, subject: "SUBJECT", description: "DESC" },
  rows_read: 3,
  blank_rows_skipped: 1,
  warnings: ["1 ticket(s) have no description (rows 4)."],
  tickets: [
    { row: 2, id: "T-0001", subject: "ASN charges 12.16.2026.xlsx", description: "MCX is claiming missing ASN.", other_fields: { Priority: "High" } },
    { row: 3, id: "T-0002", subject: "Problem with PO Extract", description: "Errors printing PO#384190.", other_fields: {} },
    { row: 4, id: "T-0003", subject: "Ship stage lanes", description: "", other_fields: {} },
  ],
};

const CLAUDE = { mode: "claude", model: "claude-opus-5-5", reason: "Using the Claude API." };
const DEMO = { mode: "demo", model: null, reason: "No ANTHROPIC_API_KEY found." };

function analysisFor(ticket, source = "claude") {
  return {
    ticket_id: ticket.id,
    row: ticket.row,
    source,
    model: source === "claude" ? "claude-opus-5-5" : null,
    analysis: {
      category: `Category for ${ticket.id}`,
      priority: "High",
      summary: `Summary of ${ticket.subject}`,
      likely_root_cause: "Concurrent program error.",
      resolution_steps: ["Open the request log.", "Fix the PO data."],
      questions_for_user: ["What is the exact error?"],
      confidence: "medium",
    },
  };
}

const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });

// Routes fetch calls by URL. `handlers` may override any route.
function mockBackend(handlers = {}) {
  const routes = {
    "/api/me": () => reply({ role: "admin", sign_in_required: false }),
    "/api/ai/status": () => reply(CLAUDE),
    "/api/excel/read": () => reply(RESULT),
    "/api/ai/analyze": (options) => reply(analysisFor(JSON.parse(options.body).ticket)),
    ...handlers,
  };
  const fn = vi.fn(async (url, options) => routes[url](options));
  vi.stubGlobal("fetch", fn);
  return fn;
}

const callsTo = (fetch, url) => fetch.mock.calls.filter(([u]) => u === url);

async function upload(user) {
  await user.upload(screen.getByLabelText("Excel file"), new File(["x"], "TICKETS.xlsx"));
  await screen.findByText("Problem with PO Extract");
}

describe("reading Excel", () => {
  it("uploads a file and lists the tickets", async () => {
    const fetch = mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);

    expect(callsTo(fetch, "/api/excel/read")).toHaveLength(1);
    const summary = screen.getByRole("region", { name: "Summary" });
    expect(within(summary).getByText("TICKETS.xlsx")).toBeInTheDocument();
    expect(within(summary).getByText("3")).toBeInTheDocument();
    expect(screen.getByText(RESULT.warnings[0])).toBeInTheDocument();
    expect(screen.getByText("Showing 3 of 3")).toBeInTheDocument();
  });

  it("filters tickets by search words", async () => {
    mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);

    await user.type(screen.getByLabelText("Search tickets"), "384190");
    expect(screen.getByText("Showing 1 of 3")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Search tickets"));
    await user.type(screen.getByLabelText("Search tickets"), "nothing-like-this");
    expect(screen.getByText("No tickets match your search.")).toBeInTheDocument();
  });

  it("opens the detail panel with the full description and other fields", async () => {
    mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("ASN charges 12.16.2026.xlsx"));

    const detail = screen.getByRole("complementary", { name: "Ticket detail" });
    expect(within(detail).getByText("MCX is claiming missing ASN.")).toBeInTheDocument();
    expect(within(detail).getByText("Priority")).toBeInTheDocument();
    await user.click(within(detail).getByLabelText("Close detail"));
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("re-reads the file when another sheet is chosen", async () => {
    const fetch = mockBackend({
      "/api/excel/read": (options) =>
        reply(options.body.get("sheet") === "Archive" ? { ...RESULT, sheet: "Archive", tickets: [] } : RESULT),
    });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.selectOptions(screen.getByLabelText("Sheet"), "Archive");

    expect(await screen.findByText("Showing 0 of 0")).toBeInTheDocument();
    expect(callsTo(fetch, "/api/excel/read")[1][1].body.get("sheet")).toBe("Archive");
  });

  it("shows the server's error message", async () => {
    mockBackend({ "/api/excel/read": () => reply({ detail: "No ticket columns found." }, 400) });
    const user = userEvent.setup();
    render(<App />);
    await user.upload(screen.getByLabelText("Excel file"), new File(["x"], "bad.xlsx"));
    expect(await screen.findByRole("alert")).toHaveTextContent("No ticket columns found.");
  });

  it("explains when the backend is not reachable", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const user = userEvent.setup();
    render(<App />);
    await user.upload(screen.getByLabelText("Excel file"), new File(["x"], "a.xlsx"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the backend");
  });
});

describe("typing a ticket", () => {
  async function typeTicket(user, subject, description) {
    if (subject) await user.type(screen.getByLabelText("Subject"), subject);
    if (description) await user.type(screen.getByLabelText("Description"), description);
    await user.click(screen.getByRole("button", { name: "Analyse ticket" }));
  }

  it("analyses a typed subject and description and shows the solution", async () => {
    const fetch = mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Type a ticket" }));
    expect(screen.queryByLabelText("Excel file")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Analyse ticket" })).toBeDisabled();

    await typeTicket(user, "PO extract fails", "Errors printing PO#384190.");
    const analysis = await screen.findByLabelText("AI analysis");
    expect(within(analysis).getByText("Summary of PO extract fails")).toBeInTheDocument();
    expect(screen.getByLabelText("Subject")).toHaveValue(""); // form is cleared for the next one

    const sent = JSON.parse(callsTo(fetch, "/api/ai/analyze")[0][1].body);
    expect(sent.ticket).toEqual({
      row: 1, id: "M-0001", subject: "PO extract fails", description: "Errors printing PO#384190.", other_fields: {},
      images: [],
    });
    expect(screen.getByText("1 of 1 analysed")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Summary" })).not.toBeInTheDocument();
  });

  it("keeps a list of typed tickets, separate from the uploaded file, and exports it", async () => {
    const xlsx = new Blob(["xlsx-bytes"]);
    const fetch = mockBackend({ "/api/excel/export": () => ({ ok: true, status: 200, blob: async () => xlsx }) });
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:export"), revokeObjectURL: vi.fn() });
    const clicked = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      clicked.push(this.download);
    });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);

    await user.click(screen.getByRole("button", { name: "Type a ticket" }));
    expect(screen.queryByText("Problem with PO Extract")).not.toBeInTheDocument();
    await typeTicket(user, "Ship lanes missing", "");
    await screen.findByText("1 of 1 analysed");
    await typeTicket(user, "", "Only a description this time.");
    await screen.findByText("2 of 2 analysed");
    expect(screen.getByRole("row", { name: /M-0002/ })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Export to Excel" }));
    await vi.waitFor(() => expect(clicked).toEqual(["Typed tickets - AI solutions.xlsx"]));
    const sent = JSON.parse(callsTo(fetch, "/api/excel/export")[0][1].body);
    expect(sent.items.map((i) => i.ticket.id)).toEqual(["M-0001", "M-0002"]);

    await user.click(screen.getByRole("button", { name: "Upload a file" }));
    expect(screen.getByText("Showing 3 of 3")).toBeInTheDocument(); // the file's list is still there
    await user.click(screen.getByRole("button", { name: "Type a ticket" }));
    expect(screen.getByText("Showing 2 of 2")).toBeInTheDocument();
  });
});

describe("screenshots on a typed ticket", () => {
  const png = (name = "error.png") => new File([new Uint8Array([137, 80, 78, 71, 1, 2, 3])], name, { type: "image/png" });
  const PNG_BASE64 = btoa(String.fromCharCode(137, 80, 78, 71, 1, 2, 3));

  async function openForm(user) {
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Type a ticket" }));
  }

  // Ctrl+V of screenshots into the description.
  async function pasteShots(user, files) {
    await user.click(screen.getByLabelText("Description"));
    await user.paste({ files, getData: () => "" });
  }

  it("has no separate screenshot button: screenshots are pasted into the description", async () => {
    mockBackend();
    const user = userEvent.setup();
    await openForm(user);
    const form = screen.getByRole("form", { name: "New ticket" });
    expect(within(form).queryByRole("button", { name: "Add screenshots" })).not.toBeInTheDocument();
    expect(within(form).queryByLabelText("Screenshot files")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Description")).toHaveAttribute("placeholder", expect.stringContaining("paste a screenshot"));
  });

  it("analyses a screenshot-only ticket and shows the screenshot in the detail panel", async () => {
    const fetch = mockBackend();
    const user = userEvent.setup();
    await openForm(user);

    await pasteShots(user, [png()]);
    const form = screen.getByRole("form", { name: "New ticket" });
    expect(await within(form).findByRole("img", { name: "error.png" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Analyse ticket" }));

    await screen.findByLabelText("AI analysis");
    const sent = JSON.parse(callsTo(fetch, "/api/ai/analyze")[0][1].body).ticket;
    expect(sent.subject).toBe("");
    expect(sent.images).toEqual([{ name: "error.png", media_type: "image/png", data: PNG_BASE64 }]);

    const detail = screen.getByRole("complementary", { name: "Ticket detail" });
    expect(within(detail).getByRole("img", { name: "error.png" })).toHaveAttribute("src", `data:image/png;base64,${PNG_BASE64}`);
    const row = screen.getByRole("row", { name: /M-0001/ });
    expect(within(row).getByText("(screenshot only)")).toBeInTheDocument();
    expect(within(row).getByText(/🖼 1/)).toBeInTheDocument();
    expect(within(form).queryByRole("img")).not.toBeInTheDocument(); // form is cleared
  });

  it("takes a pasted screenshot and lets the user remove one", async () => {
    mockBackend();
    const user = userEvent.setup();
    await openForm(user);

    await pasteShots(user, [png("image.png")]);
    expect(await screen.findByRole("img", { name: "screenshot-1.png" })).toBeInTheDocument();
    await pasteShots(user, [png("second.png")]);
    await screen.findByRole("img", { name: "second.png" });

    await user.click(screen.getByRole("button", { name: "Remove screenshot-1.png" }));
    expect(screen.queryByRole("img", { name: "screenshot-1.png" })).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "second.png" })).toBeInTheDocument();
  });

  it("stops at five screenshots", async () => {
    mockBackend();
    const user = userEvent.setup();
    await openForm(user);
    await pasteShots(user, [1, 2, 3, 4, 5, 6].map((n) => png(`s${n}.png`)));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only 5 screenshots fit");
    expect(screen.getAllByRole("img")).toHaveLength(5);
    await pasteShots(user, [png("s7.png")]);
    expect(await screen.findByRole("alert")).toHaveTextContent("No more screenshots fit");
    expect(screen.getAllByRole("img")).toHaveLength(5);
  });

  it("exports screenshot names, not the images", async () => {
    const fetch = mockBackend({ "/api/excel/export": () => ({ ok: true, status: 200, blob: async () => new Blob(["x"]) }) });
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:x"), revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const user = userEvent.setup();
    await openForm(user);
    await user.type(screen.getByLabelText("Subject"), "PO print fails");
    await pasteShots(user, [png()]);
    await screen.findByRole("img", { name: "error.png" });
    await user.click(screen.getByRole("button", { name: "Analyse ticket" }));
    await screen.findByText("1 of 1 analysed");

    await user.click(screen.getByRole("button", { name: "Export to Excel" }));
    await vi.waitFor(() => expect(callsTo(fetch, "/api/excel/export")).toHaveLength(1));
    const { ticket } = JSON.parse(callsTo(fetch, "/api/excel/export")[0][1].body).items[0];
    expect(ticket.images).toBeUndefined();
    expect(ticket.other_fields).toEqual({ Screenshots: "error.png" });
  });
});

describe("follow-up chat", () => {
  async function solve(user) {
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    await screen.findByLabelText("AI analysis");
    return screen.getByRole("region", { name: "Follow-up chat" });
  }

  const chatRoute = (text = "Open View > Requests.") => () =>
    reply({ reply: text, source: "claude", model: "claude-opus-5-5" });

  it("shows a query as code that can be copied", async () => {
    mockBackend({ "/api/ai/chat": chatRoute("Run this:\n```sql\nSELECT 1\n  FROM dual;\n```\nLook at the status.") });
    const user = userEvent.setup(); // also gives the page a clipboard
    const chat = await solve(user);
    await user.type(within(chat).getByLabelText("Message to the AI"), "Provide the query{Enter}");
    const code = await within(chat).findByLabelText("Code");
    expect(code.textContent).toBe("SELECT 1\n  FROM dual;");
    expect(within(chat).getByText("Look at the status.")).toBeInTheDocument();
    expect(chat).not.toHaveTextContent("```");
    await user.click(within(chat).getByRole("button", { name: "Copy" }));
    expect(await within(chat).findByRole("button", { name: "Copied" })).toBeInTheDocument();
    expect(await navigator.clipboard.readText()).toBe("SELECT 1\n  FROM dual;");
  });

  it("answers a follow-up question with the ticket and its solution sent along", async () => {
    const fetch = mockBackend({ "/api/ai/chat": chatRoute() });
    const user = userEvent.setup();
    const chat = await solve(user);
    expect(within(chat).getByRole("button", { name: "Update solution" })).toBeDisabled(); // nothing to use yet

    await user.type(within(chat).getByLabelText("Message to the AI"), "Where is the request log?{Enter}");
    expect(await within(chat).findByText("Open View > Requests.")).toBeInTheDocument();
    expect(within(chat).getByText("Where is the request log?")).toBeInTheDocument();
    expect(within(chat).getByLabelText("Message to the AI")).toHaveValue("");

    const sent = JSON.parse(callsTo(fetch, "/api/ai/chat")[0][1].body);
    expect(sent.ticket).toEqual(RESULT.tickets[1]);
    expect(sent.analysis.summary).toBe("Summary of Problem with PO Extract");
    expect(sent.messages).toEqual([{ role: "user", content: "Where is the request log?", images: [] }]);

    await user.type(within(chat).getByLabelText("Message to the AI"), "And step 2?");
    await user.click(within(chat).getByRole("button", { name: "Send" }));
    await vi.waitFor(() => expect(callsTo(fetch, "/api/ai/chat")).toHaveLength(2));
    const second = JSON.parse(callsTo(fetch, "/api/ai/chat")[1][1].body).messages;
    expect(second.map((m) => [m.role, m.content])).toEqual([
      ["user", "Where is the request log?"],
      ["assistant", "Open View > Requests."],
      ["user", "And step 2?"],
    ]);
  });

  it("updates the solution from the chat", async () => {
    const fetch = mockBackend({
      "/api/ai/chat": chatRoute("What is the exact error?"),
      "/api/ai/analyze": (o) => {
        const body = JSON.parse(o.body);
        const a = analysisFor(body.ticket);
        if (body.conversation) a.analysis.summary = "Updated: missing ship-to on the PO.";
        return reply(a);
      },
    });
    const user = userEvent.setup();
    const chat = await solve(user);
    await user.type(within(chat).getByLabelText("Message to the AI"), "It fails at print.{Enter}");
    await within(chat).findByText("What is the exact error?");
    await user.type(within(chat).getByLabelText("Message to the AI"), "ORA-01403 no data found{Enter}");
    await vi.waitFor(() => expect(callsTo(fetch, "/api/ai/chat")).toHaveLength(2));
    await within(chat).findAllByText("What is the exact error?");

    await user.click(within(chat).getByRole("button", { name: "Update solution" }));
    expect(await within(chat).findByText("Solution updated from this chat.")).toBeInTheDocument();
    expect(screen.getByText("Updated: missing ship-to on the PO.")).toBeInTheDocument();

    const sent = JSON.parse(callsTo(fetch, "/api/ai/analyze")[1][1].body);
    expect(sent.conversation.map((m) => m.content)).toEqual([
      "It fails at print.", "What is the exact error?", "ORA-01403 no data found", "What is the exact error?",
    ]);
  });

  it("keeps the old solution when the update fails", async () => {
    let updating = false;
    mockBackend({
      "/api/ai/chat": chatRoute("Noted."),
      "/api/ai/analyze": (o) =>
        updating ? reply({ detail: "Claude rate limit reached." }, 429) : reply(analysisFor(JSON.parse(o.body).ticket)),
    });
    const user = userEvent.setup();
    const chat = await solve(user);
    await user.type(within(chat).getByLabelText("Message to the AI"), "More info.{Enter}");
    await within(chat).findByText("Noted.");
    updating = true;
    await user.click(within(chat).getByRole("button", { name: "Update solution" }));
    expect(await within(chat).findByRole("alert")).toHaveTextContent("The solution was not updated: Claude rate limit");
    expect(screen.getByText("Summary of Problem with PO Extract")).toBeInTheDocument();
  });

  it("shows a chat error and lets the user try again", async () => {
    let attempts = 0;
    const fetch = mockBackend({
      "/api/ai/chat": (o) =>
        ++attempts === 1 ? reply({ detail: "Could not connect to the Claude API." }, 503) : chatRoute("Second time lucky.")(o),
    });
    const user = userEvent.setup();
    const chat = await solve(user);
    await user.type(within(chat).getByLabelText("Message to the AI"), "Hello?{Enter}");
    expect(await within(chat).findByRole("alert")).toHaveTextContent("Could not connect");
    expect(within(chat).getByText("Hello?")).toBeInTheDocument(); // the message is kept

    await user.click(within(chat).getByRole("button", { name: "Try again" }));
    expect(await within(chat).findByText("Second time lucky.")).toBeInTheDocument();
    expect(JSON.parse(callsTo(fetch, "/api/ai/chat")[1][1].body).messages).toHaveLength(1);
  });

  it("sends a screenshot in a chat message", async () => {
    const fetch = mockBackend({ "/api/ai/chat": chatRoute("I can see the error.") });
    const user = userEvent.setup();
    const chat = await solve(user);
    const shot = new File([new Uint8Array([137, 80, 78, 71])], "screen.png", { type: "image/png" });
    await user.upload(within(chat).getByLabelText("Screenshot files"), shot);
    await within(chat).findByRole("img", { name: "screen.png" });
    await user.click(within(chat).getByRole("button", { name: "Send" }));

    await within(chat).findByText("I can see the error.");
    const [message] = JSON.parse(callsTo(fetch, "/api/ai/chat")[0][1].body).messages;
    expect(message.content).toBe("");
    expect(message.images).toEqual([{ name: "screen.png", media_type: "image/png", data: btoa(String.fromCharCode(137, 80, 78, 71)) }]);
    expect(within(screen.getByLabelText("Chat messages")).getByRole("img", { name: "screen.png" })).toBeInTheDocument();
  });

  it("keeps each ticket's chat separate", async () => {
    mockBackend({ "/api/ai/chat": chatRoute("Answer for T-0002.") });
    const user = userEvent.setup();
    const chat = await solve(user);
    await user.type(within(chat).getByLabelText("Message to the AI"), "Question{Enter}");
    await within(chat).findByText("Answer for T-0002.");

    await user.click(screen.getByText("ASN charges 12.16.2026.xlsx"));
    expect(screen.queryByRole("region", { name: "Follow-up chat" })).not.toBeInTheDocument(); // not solved yet
    await user.click(screen.getByText("Problem with PO Extract"));
    expect(await screen.findByText("Answer for T-0002.")).toBeInTheDocument();
  });
});

describe("reusable components", () => {
  const COMPONENTS = [
    { component_id: 1, name: "PO Delta extract", description: "", type: "", module: "PO", status: "APPROVED",
      files: [{ id: 11, file_name: "PO DELTA EXTRACT.sql", attachment_type: "CODE", size_bytes: 2048 }] },
    { component_id: 2, name: "PO Extract Outbound", description: "Extracts approved POs.", type: "Interface",
      module: "PO", status: "APPROVED",
      files: [{ id: 21, file_name: "PO_Outbound_Interface.doc", attachment_type: "TEMPLATE", size_bytes: 52224 }] },
    { component_id: 3, name: "Bank Statement Upload", description: "", type: "", module: "CM", status: "PENDING",
      files: [] },
  ];
  const withComponents = (suggested, extra = {}) => (o) => {
    const a = analysisFor(JSON.parse(o.body).ticket);
    a.analysis.suggested_components = suggested;
    return reply({ ...a, components: COMPONENTS, components_note: null, ...extra });
  };

  async function openSolution(user) {
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    return screen.findByRole("region", { name: "Reusable components" });
  }

  const names = (el) => [...el.querySelectorAll(".component strong")].map((s) => s.textContent);

  it("shows only the components relevant to the ticket, others folded away", async () => {
    mockBackend({ "/api/ai/analyze": withComponents(["PO Extract Outbound"]) });
    const user = userEvent.setup();
    render(<App />);
    const section = await openSolution(user);

    const others = section.querySelector("details.other-matches");
    expect(others.open).toBe(false);
    expect(within(others).getByText(/Other library matches \(2\)/)).toBeInTheDocument();
    expect(names(others)).toEqual(["PO Delta extract", "Bank Statement Upload"]);

    const shown = [...section.querySelectorAll(":scope > ul.components > li.component")];
    expect(shown.map((li) => li.querySelector("strong").textContent)).toEqual(["PO Extract Outbound"]);
    expect(within(shown[0]).getByText("Extracts approved POs.")).toBeInTheDocument();
    expect(within(shown[0]).getByText("TEMPLATE · 51 KB")).toBeInTheDocument();
    expect(within(others).getByText("Pending")).toBeInTheDocument();

    expect(within(screen.getByRole("row", { name: /T-0002/ })).getByText("♻ 1 reusable")).toBeInTheDocument();
    const stats = within(screen.getByLabelText("Key numbers")).getAllByRole("definition").map((d) => d.textContent);
    expect(stats[3]).toBe("1"); // Reuse suggested
  });

  it("says so when the AI found no clear fit", async () => {
    mockBackend({ "/api/ai/analyze": withComponents([]) });
    const user = userEvent.setup();
    render(<App />);
    const section = await openSolution(user);
    expect(within(section).getByText("No component in the library fits this ticket.")).toBeInTheDocument();
    expect(section.querySelector(":scope > ul.components")).toBeNull();
    expect(names(section.querySelector("details.other-matches"))).toHaveLength(3);
  });

  it("explains when the component library is not available", async () => {
    mockBackend({
      "/api/ai/analyze": withComponents([], {
        components: [],
        components_note: "The Reusable Component Assistant is not running (expected at http://127.0.0.1:8001).",
      }),
    });
    const user = userEvent.setup();
    render(<App />);
    const section = await openSolution(user);
    expect(within(section).getByText(/is not running/)).toBeInTheDocument();
  });

  it("downloads a component file, and shows download errors", async () => {
    const file = new Blob(["sql"]);
    let fail = false;
    const fetch = mockBackend({
      "/api/ai/analyze": withComponents(["PO Delta extract"]),
      "/api/components/files/11/download": () =>
        fail
          ? reply({ detail: "The file couldn't be read from Oracle: ORA-12541" }, 502)
          : { ok: true, status: 200, blob: async () => file },
    });
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:f"), revokeObjectURL: vi.fn() });
    const saved = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      saved.push(this.download);
    });
    const user = userEvent.setup();
    render(<App />);
    const section = await openSolution(user);

    await user.click(within(section).getByRole("button", { name: "Download PO DELTA EXTRACT.sql" }));
    await vi.waitFor(() => expect(saved).toEqual(["PO DELTA EXTRACT.sql"]));
    expect(callsTo(fetch, "/api/components/files/11/download")).toHaveLength(1);

    fail = true;
    await user.click(within(section).getByRole("button", { name: "Download PO DELTA EXTRACT.sql" }));
    expect(await within(section).findByRole("alert")).toHaveTextContent("ORA-12541");
  });
});

describe("SOPs", () => {
  const SOPS = [
    { id: "a1", name: "04 Upload Customer Forecast", file_name: "04 Upload Customer Forecast.docx", folder: "Demand" },
    { id: "b2", name: "07 Adjust Forecast", file_name: "07 Adjust Forecast.docx", folder: "Demand" },
  ];
  const withSops = (used, extra = {}) => (o) => {
    const a = analysisFor(JSON.parse(o.body).ticket);
    a.analysis.sops_used = used;
    return reply({ ...a, sops: SOPS, sops_note: null, sops_sent: true, ...extra });
  };

  async function openSolution(handlers) {
    const fetch = mockBackend(handlers);
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    await screen.findByLabelText("AI analysis");
    return { fetch, user };
  }

  it("shows the SOP the solution follows, others folded away, and downloads it", async () => {
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:f"), revokeObjectURL: vi.fn() });
    const saved = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      saved.push(this.download);
    });
    const { fetch, user } = await openSolution({
      "/api/ai/analyze": withSops(["04 Upload Customer Forecast"]),
      "/api/sops/a1/download": () => ({ ok: true, status: 200, blob: async () => new Blob(["x"]) }),
      "/api/sops/b2/download": () => reply({ detail: "This SOP is no longer in the SOP folder." }, 404),
    });
    const section = screen.getByRole("region", { name: "SOPs" });
    const others = section.querySelector("details.other-matches");
    expect(others.open).toBe(false);
    expect(within(others).getByText("07 Adjust Forecast")).toBeInTheDocument();
    expect(within(others).queryByText("04 Upload Customer Forecast")).toBeNull();

    await user.click(within(section).getByRole("button", { name: "Download 04 Upload Customer Forecast.docx" }));
    await vi.waitFor(() => expect(saved).toEqual(["04 Upload Customer Forecast.docx"]));
    expect(callsTo(fetch, "/api/sops/a1/download")).toHaveLength(1);

    await user.click(within(others).getByText("07 Adjust Forecast"));
    expect(await within(section).findByRole("alert")).toHaveTextContent("no longer in the SOP folder");
  });

  it("lists every match and says the AI has not read them when SOPs are not sent", async () => {
    await openSolution({ "/api/ai/analyze": withSops([], { sops_sent: false }) });
    const section = screen.getByRole("region", { name: "SOPs" });
    expect(within(section).getByText(/The AI has not read them/)).toBeInTheDocument();
    expect(within(section).getAllByRole("button").map((b) => b.textContent)).toEqual(SOPS.map((s) => s.name));
    expect(section.querySelector("details")).toBeNull();
    expect(within(section).queryByText(/does not follow/)).toBeNull();
  });

  it("says why there are no SOPs", async () => {
    await openSolution({ "/api/ai/analyze": withSops([], { sops: [], sops_note: "No SOP matches this ticket." }) });
    expect(within(screen.getByRole("region", { name: "SOPs" })).getByText("No SOP matches this ticket.")).toBeInTheDocument();
  });

  it("shows nothing about SOPs when the library is switched off", async () => {
    await openSolution({ "/api/ai/analyze": withSops([], { sops: [] }) });
    expect(screen.queryByRole("region", { name: "SOPs" })).toBeNull();
  });
});

describe("SOP library", () => {
  const LIST = [
    { id: "a1", name: "PO Dates", file_name: "PO Dates.pptx", folder: "Supply", snippet: "" },
    { id: "b2", name: "07 Adjust Forecast", file_name: "07 Adjust Forecast.docx", folder: "Demand", snippet: "" },
  ];
  const listing = (sops, extra = {}) => () => reply({ sops, total: 2, synonyms: [], note: null, ...extra });

  async function openLibrary(handlers = {}) {
    const fetch = mockBackend({ "/api/sops": listing(LIST), ...handlers });
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "SOP library" }));
    return { fetch, user };
  }

  it("lists all SOPs, searches, and says which synonyms were used", async () => {
    const { fetch, user } = await openLibrary({
      "/api/sops?q=PO": listing([{ ...LIST[0], snippet: "Purchase order dates" }], { synonyms: ["purchase order"] }),
    });
    expect(await screen.findByText("Showing 2 of 2")).toBeInTheDocument();
    const names = screen.getAllByRole("button", { name: /PO Dates|Adjust Forecast/ }).map((b) => b.textContent);
    expect(names).toEqual(["Word07 Adjust Forecast", "PowerPointPO Dates"]); // by name, with the kind of file
    await user.type(screen.getByLabelText("Search SOPs"), "PO");
    expect(await screen.findByText("Showing 1 of 2")).toBeInTheDocument();
    expect(screen.getByText("Also searched for: purchase order")).toBeInTheDocument();
    expect(screen.getByText("Purchase order dates")).toBeInTheDocument();
    expect(screen.queryByText("07 Adjust Forecast")).toBeNull();
    expect(callsTo(fetch, "/api/ai/analyze")).toHaveLength(0);
  });

  it("opens an SOP to read, downloads it and closes it", async () => {
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:f"), revokeObjectURL: vi.fn() });
    const saved = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      saved.push(this.download);
    });
    const { user } = await openLibrary({
      "/api/sops/a1": () => reply({ ...LIST[0], text: "Step one.\nStep two." }),
      "/api/sops/a1/download": () => ({ ok: true, status: 200, blob: async () => new Blob(["x"]) }),
    });
    await user.click(await screen.findByRole("button", { name: /PO Dates/ }));
    const pane = await screen.findByRole("article", { name: "SOP text" });
    expect(await within(pane).findByText(/Step one\./)).toHaveTextContent("Step one. Step two.");
    await user.click(within(pane).getByRole("button", { name: "Download file" }));
    await vi.waitFor(() => expect(saved).toEqual(["PO Dates.pptx"]));
    await user.click(within(pane).getByRole("button", { name: "Close SOP" }));
    expect(screen.queryByRole("article", { name: "SOP text" })).toBeNull();
  });

  it("explains an empty result, a switched-off library and an error", async () => {
    const { user } = await openLibrary({
      "/api/sops?q=zebra": listing([]),
      "/api/sops?q=off": listing([], { total: 0, note: "The SOP library is switched off (SOP_DIR is empty)." }),
      "/api/sops/b2": () => reply({ detail: "This SOP is no longer in the SOP folder." }, 404),
    });
    await user.click(await screen.findByRole("button", { name: /07 Adjust Forecast/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no longer in the SOP folder");
    const box = screen.getByLabelText("Search SOPs");
    await user.type(box, "zebra");
    expect(await screen.findByText("No SOPs match your search.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    await user.clear(box);
    await user.type(box, "off");
    expect(await screen.findByText(/switched off/)).toBeInTheDocument();
  });

  it("finds SOPs by a similar screenshot, picked or pasted", async () => {
    let answer = { matches: [{ id: "a1", name: "PO Dates", folder: "Supply", thumbnail: "data:image/jpeg;base64,AA", similarity: 0.934 }], note: null };
    const { fetch, user } = await openLibrary({
      "/api/sops/pictures/search": () => reply(answer),
      "/api/sops/a1": () => reply({ ...LIST[0], text: "Step one." }),
    });
    await screen.findByText("Showing 2 of 2");
    await user.upload(screen.getByLabelText("Screenshot to compare"), new File(["x"], "s.png", { type: "image/png" }));
    const results = await screen.findByRole("region", { name: "Similar pictures" });
    expect(within(results).getByText("93% similar")).toBeInTheDocument();
    await user.click(within(results).getByRole("button", { name: /PO Dates/ }));
    expect(await screen.findByText("Step one.")).toBeInTheDocument();

    answer = { matches: [], note: null };
    await user.click(screen.getByLabelText("Search SOPs"));
    await user.paste({ files: [new File(["y"], "image.png", { type: "image/png" })], getData: () => "" });
    expect(await screen.findByText("No SOP has a similar picture.")).toBeInTheDocument();
    expect(callsTo(fetch, "/api/sops/pictures/search")).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "Close similar pictures" }));
    expect(screen.queryByRole("region", { name: "Similar pictures" })).toBeNull();
  });

  it("keeps the tickets while the library is open", async () => {
    mockBackend({ "/api/sops": listing(LIST) });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(await screen.findByRole("button", { name: "SOP library" }));
    expect(await screen.findByText("PO Dates")).toBeInTheDocument();
    expect(screen.queryByText("Problem with PO Extract")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Upload a file" }));
    expect(screen.getByText("Problem with PO Extract")).toBeInTheDocument();
  });
});

describe("SOP sync", () => {
  const NONE = { new: [], changed: [], moved: [], missing: [], unreadable: [], unchanged: 41 };
  const state = (changes, extra = {}) => ({
    available: true, reason: null, folders: [{ id: 0, path: "D:\\SOP", active: true, found: true }], running: false, last: null, changes: { ...NONE, ...changes }, ...extra,
  });

  // `get` returns the current state; `onStart` handles the button.
  async function openSync(get, onStart = () => reply({ started: true }, 202)) {
    const fetch = mockBackend({ "/api/sops/sync": (o) => (o?.method === "POST" ? onStart(o) : reply(get())) });
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "SOP sync" }));
    return { fetch, user };
  }
  const posts = (fetch) => callsTo(fetch, "/api/sops/sync").filter(([, o]) => o?.method === "POST");

  it("shows the changes, synchronises on request and shows the result", async () => {
    let now = state({ new: [{ id: "n1", file_name: "New.docx" }], missing: [{ id: "m1", file_name: "Gone.docx" }] });
    const { fetch, user } = await openSync(() => now, () => {
      now = state({}, { running: true, changes: null });
      setTimeout(() => {
        now = state({}, { last: { state: "ready", stored: 1, removed: 0, unchanged: 41, finished_at: "2026-12-28T10:00:00+00:00" } });
      }, 50);
      return reply({ started: true }, 202);
    });
    expect(await screen.findByText("New.docx")).toBeInTheDocument();
    expect(posts(fetch)).toHaveLength(0); // opening the tab changes nothing
    await user.click(screen.getByRole("button", { name: "Synchronise now" }));
    expect(JSON.parse(posts(fetch)[0][1].body)).toEqual({ remove: [] });
    expect(await screen.findByText(/1 saved, 0 removed, 41 unchanged/, {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText(/Oracle is up to date/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Synchronise now" })).toBeDisabled();
  });

  it("sets a schedule and shows the history", async () => {
    let now = state({}, {
      schedule: { frequency: "off", time: "02:00", weekday: 0 }, next_run: null,
      history: [
        { started_at: "2026-12-28T10:00:00+00:00", trigger: "schedule", state: "failed", reason: "Could not connect (ORA-12541)." },
        { started_at: "2026-12-28T09:00:00+00:00", trigger: "manual", state: "ready", stored: 1, removed: 0, unchanged: 41,
          saved_files: ["New.docx"], removed_files: [] },
      ],
    });
    const saved = [];
    mockBackend({
      "/api/sops/sync": () => reply(now),
      "/api/sops/sync/schedule": (o) => {
        saved.push([o.method, JSON.parse(o.body)]);
        now = { ...now, schedule: JSON.parse(o.body), next_run: "2099-01-02T07:30:00+00:00" };
        return reply({});
      },
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "SOP sync" }));

    const rows = within(await screen.findByRole("region", { name: "History" })).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent(/By schedule.*Failed.*ORA-12541/);
    expect(rows[2]).toHaveTextContent(/By hand.*Done.*Saved: New\.docx/);

    const form = screen.getByRole("form", { name: "Schedule" });
    expect(within(form).getByRole("button", { name: "Save schedule" })).toBeDisabled();
    expect(within(form).queryByLabelText("Time (server)")).toBeNull();
    await user.selectOptions(within(form).getByLabelText("Repeat"), "weekly");
    await user.selectOptions(within(form).getByLabelText("Day"), "Friday");
    fireEvent.change(within(form).getByLabelText("Time (server)"), { target: { value: "07:30" } });
    await user.click(within(form).getByRole("button", { name: "Save schedule" }));
    expect(await screen.findByText(/Next run:/)).toBeInTheDocument();
    expect(saved).toEqual([["PUT", { frequency: "weekly", time: "07:30", weekday: 4 }]]);
  });

  it("adds, disables and removes folders, and shows the changes", async () => {
    let folders = [{ id: 0, path: "D:\\SOP", active: true, found: true }];
    const sent = [];
    const one = (o) => {
      sent.push([o.method, o.body && JSON.parse(o.body)]);
      folders = o.method === "DELETE" ? folders.slice(0, 1) : [folders[0], { ...folders[1], active: false, found: null }];
      return reply({ saved: true });
    };
    mockBackend({
      "/api/sops/sync": () => reply(state({}, { folders, folder_history: sent.length
        ? [{ path: "E:\\HR", action: "DISABLED", changed_at: "2026-12-29T10:00:00+00:00" }] : [] })),
      "/api/sops/folders": (o) => {
        const { path } = JSON.parse(o.body);
        if (path === "D:\\None") return reply({ detail: "This folder was not found." }, 400);
        folders = [{ ...folders[0], id: 1 }, { id: 2, path, active: true, found: false }];
        return reply({ saved: true }, 201);
      },
      "/api/sops/folders/2": one,
    });
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "SOP sync" }));
    const card = within(await screen.findByRole("region", { name: "Folders" }));
    expect(card.getByText("From SOP_DIR in Backend/.env")).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Disable D:\\SOP" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Remove D:\\SOP" })).toBeInTheDocument();
    expect(card.getByText("No changes yet.")).toBeInTheDocument();

    const input = card.getByLabelText("Folder path");
    fireEvent.change(input, { target: { value: "D:\\None" } });
    await user.click(card.getByRole("button", { name: "Add folder" }));
    expect(await card.findByRole("alert")).toHaveTextContent("not found");
    expect(input).toHaveValue("D:\\None"); // kept, to correct it

    fireEvent.change(input, { target: { value: "E:\\HR" } });
    await waitFor(() => expect(card.getByRole("button", { name: "Add folder" })).toBeEnabled());
    await user.click(card.getByRole("button", { name: "Add folder" }));
    expect(await card.findByText("E:\\HR")).toBeInTheDocument();
    expect(card.queryByRole("alert")).toBeNull();
    expect(input).toHaveValue("");
    expect(screen.getByText(/Not reached: E:\\HR/)).toBeInTheDocument();

    await waitFor(() => expect(card.getByRole("button", { name: "Disable E:\\HR" })).toBeEnabled());
    await user.click(card.getByRole("button", { name: "Disable E:\\HR" }));
    expect(await card.findByRole("button", { name: "Enable E:\\HR" })).toBeInTheDocument();
    expect(within(card.getByRole("table", { name: "Folder changes" })).getAllByRole("row")[1]).toHaveTextContent(/Disabled.*HR/);
    expect(screen.queryByText(/Not reached/)).toBeNull();
    await waitFor(() => expect(card.getByRole("button", { name: "Remove E:\\HR" })).toBeEnabled());
    await user.click(card.getByRole("button", { name: "Remove E:\\HR" }));
    await waitFor(() => expect(card.queryByRole("button", { name: "Remove E:\\HR" })).toBeNull());
    expect(sent).toEqual([["PUT", { active: false }], ["DELETE", undefined]]);
  });

  it("removes SOPs from Oracle only when that is ticked", async () => {
    const { fetch, user } = await openSync(() => state({ missing: [{ id: "m1", file_name: "Gone.docx" }] }));
    const button = await screen.findByRole("button", { name: "Synchronise now" });
    expect(button).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Also remove/ }));
    await user.click(button);
    expect(JSON.parse(posts(fetch)[0][1].body)).toEqual({ remove: ["m1"] });
  });

  it("synchronises only the ticked folders", async () => {
    const folders = [
      { id: 1, path: "D:\\SOP", active: true, found: true },
      { id: 2, path: "E:\\HR", active: true, found: true },
      { id: 3, path: "F:\\Old", active: false, found: null },
    ];
    const { fetch, user } = await openSync(() =>
      state({ new: [{ id: "a", file_name: "A.docx", folder_id: 1 }, { id: "b", file_name: "B.docx", folder_id: 2 }] }, { folders }));
    const sop = await screen.findByRole("checkbox", { name: "Synchronise D:\\SOP" });
    const hr = screen.getByRole("checkbox", { name: "Synchronise E:\\HR" });
    const all = screen.getByRole("checkbox", { name: /All folders/ });
    const button = screen.getByRole("button", { name: "Synchronise now" });
    const old = screen.getByRole("checkbox", { name: "Synchronise F:\\Old" });
    expect(sop).toBeChecked();
    expect(hr).toBeChecked();
    expect(old).toBeDisabled();
    expect(old).not.toBeChecked();

    await user.click(all);
    expect(sop).not.toBeChecked();
    expect(button).toBeDisabled(); // nothing ticked
    await user.click(hr);
    expect(all).not.toBeChecked();
    expect(screen.getByText(/1 of 2 files/)).toBeInTheDocument();
    expect(screen.getByText("D:\\SOP (not ticked)")).toBeInTheDocument();
    await user.click(button);
    expect(JSON.parse(posts(fetch)[0][1].body)).toEqual({ remove: [], folders: [2] });
  });

  it("says why it can't synchronise, and shows a failed run", async () => {
    let now = state({}, { available: false, reason: "The SOP folder was not found.", changes: null });
    const { user } = await openSync(() => now);
    expect(await screen.findByText("The SOP folder was not found.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Synchronise now" })).toBeNull();
    now = state({}, { last: { state: "failed", reason: "Could not connect (ORA-12541).", finished_at: "2026-12-28T10:00:00+00:00" } });
    await user.click(screen.getByRole("button", { name: "Check again" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("ORA-12541");
  });
});

describe("password protection", () => {
  // A backend with two accounts: 401 unless the right token is sent.
  function protectedBackend() {
    const roles = { "Bearer tok-1": "user", "Bearer tok-2": "admin" };
    const authed = (o) => roles[o?.headers?.Authorization];
    const guard = (handler) => (o) => (authed(o) ? handler(o) : reply({ detail: "Please sign in." }, 401));
    return mockBackend({
      "/api/login": (o) => {
        const token = { "user/secret": "tok-1", "admin/top": "tok-2" }[Object.values(JSON.parse(o.body)).join("/")];
        return token
          ? reply({ token, expires_in_hours: 12, role: roles[`Bearer ${token}`] })
          : reply({ detail: "Wrong user name or password." }, 401);
      },
      "/api/me": guard((o) => reply({ role: authed(o), sign_in_required: true })),
      "/api/ai/status": guard(() => reply(CLAUDE)),
      "/api/excel/read": guard(() => reply(RESULT)),
    });
  }

  it("asks for the password, rejects a wrong one, then lets the user in", async () => {
    protectedBackend();
    const user = userEvent.setup();
    render(<App />);
    const form = await screen.findByRole("form", { name: "Sign in" });
    expect(screen.queryByLabelText("Excel file")).not.toBeInTheDocument();

    await user.type(within(form).getByLabelText("User name"), "user");
    await user.type(within(form).getByLabelText("Password"), "guess");
    await user.click(within(form).getByRole("button", { name: "Sign in" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("Wrong user name or password.");

    await user.clear(within(form).getByLabelText("Password"));
    await user.type(within(form).getByLabelText("Password"), "secret");
    await user.click(within(form).getByRole("button", { name: "Sign in" }));

    expect(await screen.findByLabelText("Excel file")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Sign in" })).not.toBeInTheDocument();
    expect(sessionStorage.getItem("ticket-app-token")).toBe("tok-1");
    await upload(user); // calls now carry the token
  });

  async function signIn(user, name, password) {
    await user.type(await screen.findByLabelText("User name"), name);
    await user.type(screen.getByLabelText("Password"), password);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("button", { name: "Sign out" });
  }

  it("shows the SOP tabs to admin only, and signing out clears the page", async () => {
    sessionStorage.clear();
    protectedBackend();
    const user = userEvent.setup();
    render(<App />);
    await signIn(user, "user", "secret");
    expect(screen.getByText("user")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Type a ticket" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^SOP/ })).toBeNull();
    await upload(user);

    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(sessionStorage.getItem("ticket-app-token")).toBeNull();
    await signIn(user, "admin", "top");
    expect(screen.getByRole("button", { name: "SOP library" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "SOP sync" })).toBeInTheDocument();
    expect(screen.queryByText("Problem with PO Extract")).toBeNull(); // the other person's tickets are gone
  });

  it("goes back to sign-in when the session has expired", async () => {
    protectedBackend();
    sessionStorage.setItem("ticket-app-token", "tok-1");
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByLabelText("Excel file")).toBeInTheDocument();

    sessionStorage.setItem("ticket-app-token", "expired"); // e.g. backend restarted
    await user.upload(screen.getByLabelText("Excel file"), new File(["x"], "TICKETS.xlsx"));
    expect(await screen.findByRole("form", { name: "Sign in" })).toBeInTheDocument();
    expect(sessionStorage.getItem("ticket-app-token")).toBeNull();
  });
});

describe("dark mode", () => {
  it("switches theme and remembers the choice", async () => {
    localStorage.clear();
    mockBackend();
    const user = userEvent.setup();
    const { unmount } = render(<App />);
    const toggle = screen.getByRole("button", { name: "Dark mode" });
    expect(document.documentElement.dataset.theme).toBe("light"); // jsdom has no dark system setting
    expect(toggle).toHaveAttribute("aria-pressed", "false");

    await user.click(toggle);
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(toggle).toHaveTextContent("Light");
    expect(localStorage.getItem("ticket-app-theme")).toBe("dark");

    unmount();
    render(<App />); // a new visit keeps dark
    expect(document.documentElement.dataset.theme).toBe("dark");
    await user.click(screen.getByRole("button", { name: "Dark mode" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    localStorage.clear();
  });
});

describe("AI solutions", () => {
  it("does not show which AI is in use in the header", async () => {
    const fetch = mockBackend();
    render(<App />);
    await vi.waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).includes("/api/ai/status"))).toBe(true));
    expect(screen.queryByText(/^AI:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/claude-opus-5-5/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Demo mode:/)).not.toBeInTheDocument();
  });

  it("does not show which model wrote the solution, or an 'Analyse again' link", async () => {
    mockBackend({
      "/api/ai/status": () => reply({ mode: "gemini", model: "gemini-2.5-flash", reason: "Using the Google Gemini API." }),
      "/api/ai/analyze": (o) => reply({ ...analysisFor(JSON.parse(o.body).ticket), source: "gemini", model: "gemini-2.5-flash" }),
    });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    const analysis = await screen.findByLabelText("AI analysis");
    expect(within(analysis).getByText("Summary of Problem with PO Extract")).toBeInTheDocument();
    expect(screen.queryByText(/gemini-2.5-flash/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Generated by/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Analyse again" })).not.toBeInTheDocument();
  });

  it("warns clearly in demo mode and labels demo answers", async () => {
    mockBackend({
      "/api/ai/status": () => reply(DEMO),
      "/api/ai/analyze": (o) => reply(analysisFor(JSON.parse(o.body).ticket, "demo")),
    });
    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByText(/answers are sample text, not real AI/)).toBeInTheDocument();

    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    expect(await screen.findByText(/Demo answer: sample text from simple rules/)).toBeInTheDocument();
  });

  it("gets a solution for one ticket and shows it in the detail panel and the table", async () => {
    const fetch = mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));

    const analysis = await screen.findByLabelText("AI analysis");
    expect(within(analysis).getByText("Summary of Problem with PO Extract")).toBeInTheDocument();
    expect(within(analysis).getByText("Concurrent program error.")).toBeInTheDocument();
    expect(within(analysis).getByText("Open the request log.")).toBeInTheDocument();
    expect(within(analysis).getByText("What is the exact error?")).toBeInTheDocument();

    const row = screen.getByRole("row", { name: /T-0002/ });
    expect(within(row).getByText("Category for T-0002")).toBeInTheDocument();
    expect(screen.getByText("1 of 3 analysed")).toBeInTheDocument();

    const sent = JSON.parse(callsTo(fetch, "/api/ai/analyze")[0][1].body);
    expect(sent.ticket).toEqual(RESULT.tickets[1]);
  });

  it("shows an AI error and lets the user try again", async () => {
    let attempts = 0;
    mockBackend({
      "/api/ai/analyze": (o) =>
        ++attempts === 1
          ? reply({ detail: "Claude rate limit reached. Wait a minute and try again." }, 429)
          : reply(analysisFor(JSON.parse(o.body).ticket)),
    });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("rate limit");
    expect(within(screen.getByRole("row", { name: /T-0002/ })).getByText("Failed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("AI analysis")).toBeInTheDocument();
  });

  it("analyses all tickets, skipping ones already solved", async () => {
    const fetch = mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    await screen.findByLabelText("AI analysis");

    await user.click(screen.getByRole("button", { name: "Analyse all" }));
    expect(await screen.findByText("3 of 3 analysed")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Analyse all" })).toBeDisabled();
    expect(screen.getByText("Category for T-0001")).toBeInTheDocument();
    expect(screen.getByText("Category for T-0003")).toBeInTheDocument();
    expect(callsTo(fetch, "/api/ai/analyze")).toHaveLength(3); // T-0002 was not sent twice
  });

  it("shows progress and can cancel 'Analyse all'", async () => {
    const pending = [];
    mockBackend({ "/api/ai/analyze": (o) => new Promise((resolve) => pending.push(() => resolve(reply(analysisFor(JSON.parse(o.body).ticket))))) });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByRole("button", { name: "Analyse all" }));

    expect(await screen.findByText("Analysing 0 of 3")).toBeInTheDocument();
    expect(screen.getByLabelText("Analysis progress")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByText("0 of 3 analysed")).toBeInTheDocument();

    pending.forEach((resolve) => resolve()); // late answers after cancel are ignored
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.getByText("0 of 3 analysed")).toBeInTheDocument();
  });

  it("shows the key numbers in the hero: tickets, analysed, high or critical", async () => {
    mockBackend({
      "/api/ai/analyze": (o) => {
        const t = JSON.parse(o.body).ticket;
        const a = analysisFor(t);
        a.analysis.priority = t.id === "T-0002" ? "Low" : "Critical";
        return reply(a);
      },
    });
    const user = userEvent.setup();
    render(<App />);
    const stats = () => within(screen.getByLabelText("Key numbers")).getAllByRole("definition").map((d) => d.textContent);
    expect(stats()).toEqual(["–", "–", "–", "–", "–"]);

    await upload(user);
    expect(stats()).toEqual(["3", "0", "0", "0", "1"]);
    await user.click(screen.getByRole("button", { name: "Analyse all" }));
    await screen.findByText("3 of 3 analysed");
    expect(stats()).toEqual(["3", "3", "2", "0", "1"]);
  });

  it("exports tickets with their AI solutions to Excel", async () => {
    const xlsx = new Blob(["xlsx-bytes"]);
    const fetch = mockBackend({ "/api/excel/export": () => ({ ok: true, status: 200, blob: async () => xlsx }) });
    const createURL = vi.fn(() => "blob:export");
    vi.stubGlobal("URL", { ...URL, createObjectURL: createURL, revokeObjectURL: vi.fn() });
    const clicked = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
      clicked.push({ href: this.getAttribute("href"), download: this.download });
    });

    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    const exportButton = screen.getByRole("button", { name: "Export to Excel" });
    expect(exportButton).toBeDisabled(); // nothing analysed yet

    await user.click(screen.getByText("Problem with PO Extract"));
    await user.click(screen.getByRole("button", { name: "Get solution" }));
    await screen.findByLabelText("AI analysis");
    await user.click(exportButton);

    await vi.waitFor(() => expect(clicked).toHaveLength(1));
    expect(createURL).toHaveBeenCalledWith(xlsx);
    expect(clicked[0]).toEqual({ href: "blob:export", download: "TICKETS - AI solutions.xlsx" });

    const sent = JSON.parse(callsTo(fetch, "/api/excel/export")[0][1].body);
    expect(sent.file_name).toBe("TICKETS.xlsx");
    expect(sent.items.map((i) => [i.ticket.id, i.result?.analysis.summary ?? null])).toEqual([
      ["T-0001", null],
      ["T-0002", "Summary of Problem with PO Extract"],
      ["T-0003", null],
    ]);
  });

  it("shows an export error", async () => {
    mockBackend({ "/api/excel/export": () => reply({ detail: "There are no tickets to export." }, 400) });
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByRole("button", { name: "Analyse all" }));
    await screen.findByText("3 of 3 analysed");
    await user.click(screen.getByRole("button", { name: "Export to Excel" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("There are no tickets to export.");
  });

  it("searches by AI category once tickets are analysed", async () => {
    mockBackend();
    const user = userEvent.setup();
    render(<App />);
    await upload(user);
    await user.click(screen.getByRole("button", { name: "Analyse all" }));
    await screen.findByText("3 of 3 analysed");

    await user.type(screen.getByLabelText("Search tickets"), "category for t-0003");
    expect(screen.getByText("Showing 1 of 3")).toBeInTheDocument();
  });
});
