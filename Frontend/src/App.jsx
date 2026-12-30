import { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import {
  AuthRequiredError,
  analyzeTicket,
  chatAboutTicket,
  downloadComponentFile,
  downloadSop,
  exportExcel,
  getAIStatus,
  getMe,
  login,
  logout,
  readExcel,
} from "./api.js";
import SopLibrary from "./SopLibrary.jsx";
import SopSync from "./SopSync.jsx";
import ComponentSync from "./ComponentSync.jsx";
import ConnectionTests from "./ConnectionTests.jsx";
import { saveBlob } from "./files.js";

const ComponentLibrary = lazy(() => import("./ComponentLibrary.jsx")); // large, and only for admin

function formatBytes(n) {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

const PREVIEW_LENGTH = 120;
const PARALLEL_REQUESTS = 3; // how many tickets "Analyse all" sends to the AI at once

function preview(text) {
  return text.length > PREVIEW_LENGTH ? `${text.slice(0, PREVIEW_LENGTH)}…` : text;
}

function matches(ticket, analysis, query) {
  const a = analysis?.data?.analysis;
  const haystack = [ticket.id, ticket.subject, ticket.description, ...Object.values(ticket.other_fields), a?.category, a?.priority]
    .join(" ")
    .toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => haystack.includes(word));
}

function UploadZone({ onFile, busy, compact }) {
  const inputRef = useRef(null);
  const [dragging, setDragging] = useState(false);
  const pick = (files) => files && files[0] && onFile(files[0]);

  return (
    <div
      className={`upload ${compact ? "upload-compact" : ""} ${dragging ? "dragging" : ""}`}
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragging(false);
        pick(e.dataTransfer.files);
      }}
    >
      <div className="upload-text">
        <strong>{compact ? "Drop another Excel or CSV file here" : "Drop an Excel or CSV file here"}</strong>
        <span className="hint">.xlsx, .xlsm or .csv, up to 100 MB, with a SUBJECT and/or DESC column.</span>
      </div>
      <button
        type="button"
        className={`btn ${compact ? "btn-ghost" : "btn-primary"}`}
        onClick={() => inputRef.current.click()}
        disabled={busy}
      >
        {busy ? "Reading…" : "Choose file"}
      </button>
      <input
        ref={inputRef}
        type="file"
        accept=".xlsx,.xlsm,.csv"
        aria-label="Excel file"
        hidden
        onChange={(e) => {
          pick(e.target.files);
          e.target.value = "";
        }}
      />
    </div>
  );
}

// ---- Theme: "light" | "dark". Saved in localStorage; first visit follows the system setting.
// index.html applies the saved theme before React starts, so the page never flashes the wrong one.
const THEME_KEY = "ticket-app-theme";

// Storage can be blocked (strict privacy settings); the theme then simply isn't remembered.
function readSavedTheme() {
  try {
    return window.localStorage.getItem(THEME_KEY);
  } catch {
    return null;
  }
}

function saveTheme(theme) {
  try {
    window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    /* not remembered */
  }
}

function initialTheme() {
  const saved = readSavedTheme();
  if (saved === "light" || saved === "dark") return saved;
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function ThemeToggle({ theme, onChange }) {
  const dark = theme === "dark";
  return (
    <button
      type="button"
      className="theme-toggle"
      aria-pressed={dark}
      aria-label="Dark mode"
      onClick={() => onChange(dark ? "light" : "dark")}
    >
      {dark ? "☀ Light" : "☾ Dark"}
    </button>
  );
}

function SignIn({ onSignedIn }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await login(username.trim(), password);
      onSignedIn();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  return (
    <form className="signin" onSubmit={submit} aria-label="Sign in">
      <h2>Sign in</h2>
      <p className="muted">This app is password protected. Ask the person who shared the link for the user name and password.</p>
      <label className="label" htmlFor="username">
        User name
      </label>
      <input
        id="username"
        autoComplete="username"
        autoCapitalize="none"
        spellCheck={false}
        autoFocus
        maxLength={100}
        value={username}
        onChange={(e) => setUsername(e.target.value)}
      />
      <label className="label" htmlFor="password">
        Password
      </label>
      <input
        id="password"
        type="password"
        autoComplete="current-password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
      />
      {error && (
        <p className="callout callout-danger" role="alert">
          {error}
        </p>
      )}
      <button type="submit" className="btn btn-primary" disabled={busy || !username.trim() || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </button>
    </form>
  );
}

function Stat({ label, value }) {
  return (
    <div className="stat">
      <dd className="stat-value">{value ?? "–"}</dd>
      <dt className="stat-label">{label}</dt>
    </div>
  );
}

function Summary({ result, onSheet, busy }) {
  const { columns } = result;
  return (
    <section className="filebar" aria-label="Summary">
      <div>
        <span className="label">File</span>
        <span>{result.file_name}</span>
      </div>
      <div>
        <span className="label">Sheet</span>
        {result.sheets.length > 1 ? (
          <select aria-label="Sheet" value={result.sheet} disabled={busy} onChange={(e) => onSheet(e.target.value)}>
            {result.sheets.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        ) : (
          <span>{result.sheet}</span>
        )}
      </div>
      <div>
        <span className="label">Tickets</span>
        <span className="num">{result.tickets.length}</span>
      </div>
      <div>
        <span className="label">Blank rows skipped</span>
        <span className="num">{result.blank_rows_skipped}</span>
      </div>
      <div>
        <span className="label">Columns used</span>
        <span>
          ID: <code>{columns.id ?? "generated"}</code> · Subject: <code>{columns.subject ?? "none"}</code> ·
          Description: <code>{columns.description ?? "none"}</code>
        </span>
      </div>
    </section>
  );
}

// Priority uses the brand status pills: colour plus the word, never colour alone.
function PriorityChip({ priority }) {
  return <span className={`pill priority-${priority.toLowerCase()}`}>{priority}</span>;
}

function AICell({ state }) {
  if (!state) return <span className="faint">—</span>;
  if (state.status === "loading") return <span className="muted">Analysing…</span>;
  if (state.status === "error") return <span className="pill pill-danger">Failed</span>;
  const a = state.data.analysis;
  const reuse = a.suggested_components?.length ?? 0;
  return (
    <span className="ai-cell">
      <PriorityChip priority={a.priority} /> <span className="muted">{a.category}</span>
      {reuse > 0 && (
        <span className="pill pill-ok" title="Reusable components suggested">
          ♻ {reuse} reusable
        </span>
      )}
    </span>
  );
}

const STATUS_PILL = { APPROVED: "pill-ok", PENDING: "", REJECTED: "pill-danger" };

function titleCase(s) {
  return s ? s.charAt(0) + s.slice(1).toLowerCase() : "";
}

// Components for the selected ticket: only the ones the AI judged relevant to it.
// The other search hits stay folded away, clearly marked as not judged relevant.
function ComponentsView({ components, note, suggested }) {
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(null);
  const picked = new Set(suggested);
  const relevant = components.filter((c) => picked.has(c.name));
  const others = components.filter((c) => !picked.has(c.name));

  const renderList = (list) => (
    <ul className="components">
      {list.map((c) => (
        <li key={c.component_id} className={picked.has(c.name) ? "component recommended" : "component"}>
          <div className="component-head">
            <strong>{c.name}</strong>
          </div>
          <div className="component-meta">
            {c.status && <span className={`pill ${STATUS_PILL[c.status] ?? ""}`}>{titleCase(c.status)}</span>}
            <span className="muted small">{[c.type, c.module].filter(Boolean).join(" · ")}</span>
          </div>
          {c.description && <p className="muted small">{c.description}</p>}
          <ul className="component-files">
            {c.files.map((f) => (
              <li key={f.id}>
                <button
                  type="button"
                  className="link"
                  onClick={() => download(f)}
                  disabled={downloading === f.id}
                  aria-label={`Download ${f.file_name}`}
                >
                  {downloading === f.id ? "Downloading…" : f.file_name}
                </button>{" "}
                <span className="faint small">{[f.attachment_type, formatBytes(f.size_bytes)].filter(Boolean).join(" · ")}</span>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  );

  const download = async (file) => {
    setError("");
    setDownloading(file.id);
    try {
      saveBlob(await downloadComponentFile(file.id), file.file_name);
    } catch (e) {
      setError(e.message);
    } finally {
      setDownloading(null);
    }
  };

  return (
    <section aria-label="Reusable components">
      <h3 className="kicker">Reusable components for this ticket</h3>
      {components.length === 0 ? (
        <p className="muted small">{note || "No matching components found in the library."}</p>
      ) : (
        <>
          {relevant.length > 0 ? (
            renderList(relevant)
          ) : (
            <p className="muted small">No component in the library fits this ticket.</p>
          )}
          {others.length > 0 && (
            <details className="other-matches">
              <summary className="small">
                Other library matches ({others.length}), not judged relevant to this ticket
              </summary>
              {renderList(others)}
            </details>
          )}
        </>
      )}
      {error && (
        <p className="callout callout-danger small" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

// The company's SOPs for the selected ticket: the ones the solution follows, then other search hits, folded
// away. If the AI was not given the SOPs (sent = false), all matches are listed and the page says so.
// Nothing is shown when the SOP library is switched off (no matches and no note).
function SopsView({ sops, note, used, sent }) {
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(null);
  if (sops.length === 0 && !note) return null;
  const picked = new Set(used);
  const followed = sops.filter((s) => picked.has(s.name));
  const others = sent ? sops.filter((s) => !picked.has(s.name)) : [];

  const download = async (sop) => {
    setError("");
    setDownloading(sop.id);
    try {
      saveBlob(await downloadSop(sop.id), sop.file_name);
    } catch (e) {
      setError(e.message);
    } finally {
      setDownloading(null);
    }
  };

  const renderList = (list) => (
    <ul className="components">
      {list.map((s) => (
        <li key={s.id} className={picked.has(s.name) ? "component recommended" : "component"}>
          <button
            type="button"
            className="link"
            onClick={() => download(s)}
            disabled={downloading === s.id}
            aria-label={`Download ${s.file_name}`}
          >
            {downloading === s.id ? "Downloading…" : s.name}
          </button>
        </li>
      ))}
    </ul>
  );

  return (
    <section aria-label="SOPs">
      <h3 className="kicker">SOPs for this ticket</h3>
      {sops.length === 0 && <p className="muted small">{note}</p>}
      {!sent && sops.length > 0 && (
        <>
          <p className="muted small">
            Possible matches from a search on this server. The AI has not read them, so check its steps against the SOP.
          </p>
          {renderList(sops)}
        </>
      )}
      {sent && followed.length > 0 && renderList(followed)}
      {sent && sops.length > 0 && followed.length === 0 && (
        <p className="muted small">The solution does not follow a specific SOP.</p>
      )}
      {others.length > 0 && (
        <details className="other-matches">
          <summary className="small">Other SOP matches ({others.length}), not used in this solution</summary>
          {renderList(others)}
        </details>
      )}
      {error && (
        <p className="callout callout-danger small" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

function AnalysisView({ state, onAnalyze }) {
  if (!state) {
    return (
      <div className="empty-state">
        <p>No solution yet for this ticket.</p>
        <button type="button" className="btn btn-ghost btn-red" onClick={onAnalyze}>
          Get solution
        </button>
      </div>
    );
  }
  if (state.status === "loading") return <p className="muted">Analysing the ticket…</p>;
  if (state.status === "error") {
    return (
      <>
        <div className="callout callout-danger" role="alert">
          {state.error}
        </div>
        <button type="button" className="btn btn-ghost" onClick={onAnalyze}>
          Try again
        </button>
      </>
    );
  }

  const { analysis: a, source } = state.data;
  return (
    <div className="analysis" aria-label="AI analysis">
      {source === "demo" && (
        <p className="callout callout-warning small">
          Demo answer: sample text from simple rules, not from an AI. Add an API key for real analysis.
        </p>
      )}
      <div className="analysis-meta">
        <PriorityChip priority={a.priority} />
        <span className="pill">{a.category}</span>
        <span className="muted small">Confidence: {a.confidence}</span>
      </div>
      <div className="so-what">
        <strong>Summary</strong>
        <p>{a.summary}</p>
      </div>
      <h3 className="kicker">Likely root cause</h3>
      <p>{a.likely_root_cause}</p>
      <h3 className="kicker">Resolution steps</h3>
      <ol>
        {a.resolution_steps.map((step, i) => (
          <li key={i}>{step}</li>
        ))}
      </ol>
      {a.questions_for_user.length > 0 && (
        <>
          <h3 className="kicker">Ask the user</h3>
          <ul>
            {a.questions_for_user.map((q, i) => (
              <li key={i}>{q}</li>
            ))}
          </ul>
        </>
      )}
      <SopsView
        key={`sops-${state.data.row}`}
        sops={state.data.sops ?? []}
        note={state.data.sops_note}
        used={a.sops_used ?? []}
        sent={state.data.sops_sent ?? false}
      />
      <ComponentsView
        key={state.data.row}
        components={state.data.components ?? []}
        note={state.data.components_note}
        suggested={a.suggested_components ?? []}
      />
    </div>
  );
}

const MAX_CHAT_IMAGES = 10; // ticket and its chat together (the backend's limit)

// A chat message; the parts between ``` lines are code, shown with a button to copy them.
function ChatText({ text }) {
  const parts = text.split(/^[ \t]*```.*(?:\n|$)/m); // text, code, text, …
  return parts.map((part, i) => {
    const shown = part.replace(/^\n+|\s+$/g, "");
    if (!shown) return null;
    return i % 2 ? <ChatCode key={i} code={shown} /> : <p key={i} className="chat-text">{shown}</p>;
  });
}

function ChatCode({ code }) {
  const [label, setLabel] = useState("Copy");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setLabel("Copied");
    } catch {
      setLabel("Select the text to copy it");
    }
    setTimeout(() => setLabel("Copy"), 2500);
  };
  return (
    <div className="chat-code">
      <div className="chat-code-head">
        <span className="muted small">Written by AI: test it before you share it</span>
        <button type="button" className="btn btn-ghost btn-small" onClick={copy}>
          {label}
        </button>
      </div>
      <pre tabIndex={0} aria-label="Code">{code}</pre>
    </div>
  );
}

// The follow-up chat under a ticket's solution: ask for more detail, or give the AI more information,
// then optionally have the solution rewritten from the conversation.
function ChatView({ ticket, chat, onSend, onRetry, onUpdate }) {
  const messages = chat?.messages ?? [];
  const status = chat?.status ?? "idle";
  const busy = status === "sending" || status === "updating";
  const [text, setText] = useState("");
  const used = (ticket.images?.length ?? 0) + messages.reduce((n, m) => n + (m.images?.length ?? 0), 0);
  const attach = useAttachments(Math.min(MAX_IMAGES, MAX_CHAT_IMAGES - used), "this chat");
  const listRef = useRef(null);
  const canSend = (text.trim() || attach.images.length > 0) && !busy && !attach.reading;
  const hasReply = messages.some((m) => m.role === "assistant");

  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [messages.length, status]);

  const send = () => {
    if (!canSend) return;
    onSend(text.trim(), attach.images);
    setText("");
    attach.clear();
  };

  return (
    <section className="chat" aria-label="Follow-up chat">
      <h3 className="kicker">Ask a follow-up</h3>
      {messages.length === 0 && (
        <p className="muted small">
          Need a query or more detail on a step, or have more information? Ask here, answer the AI's questions, or add error
          text and screenshots. Then update the solution from the chat.
        </p>
      )}
      {messages.length > 0 && (
        <ol className="chat-log" ref={listRef} aria-label="Chat messages">
          {messages.map((m, i) =>
            m.role === "note" ? (
              <li key={i} className="chat-note">
                {m.content}
              </li>
            ) : (
              <li key={i} className={`chat-msg chat-${m.role}`}>
                <span className="chat-who">{m.role === "user" ? "You" : "AI"}</span>
                {m.images?.length > 0 && <Thumbnails images={m.images} />}
                {m.content &&
                  (m.role === "assistant" ? <ChatText text={m.content} /> : <p className="chat-text">{m.content}</p>)}
              </li>
            ),
          )}
          {status === "sending" && <li className="chat-note">AI is answering…</li>}
          {status === "updating" && <li className="chat-note">Updating the solution from this chat…</li>}
        </ol>
      )}
      {status === "error" && (
        <div className="callout callout-danger small" role="alert">
          {chat.error}{" "}
          {chat.failed === "send" && (
            <button type="button" className="link" onClick={onRetry}>
              Try again
            </button>
          )}
        </div>
      )}
      <div className={`chat-compose ${attach.dragging ? "dragging" : ""}`} {...attach.dropTarget}>
        {attach.images.length > 0 && <Thumbnails images={attach.images} onRemove={attach.remove} />}
        <textarea
          rows={3}
          aria-label="Message to the AI"
          placeholder="e.g. Where do I find the request log? or: The error says ORA-01403…  (Enter to send, Shift+Enter for a new line)"
          value={text}
          maxLength={20000}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }}
        />
        <div className="chat-actions">
          <ScreenshotPicker attach={attach} label="Add screenshot" className="btn btn-ghost btn-small" />
          <span className="spacer" />
          <button
            type="button"
            className="btn btn-ghost btn-small"
            onClick={onUpdate}
            disabled={!hasReply || busy}
            title={hasReply ? "Rewrite the solution using this chat" : "Chat with the AI first"}
          >
            Update solution
          </button>
          <button type="button" className="btn btn-primary btn-small" onClick={send} disabled={!canSend}>
            Send
          </button>
        </div>
      </div>
      {attach.error && (
        <p className="callout callout-danger small" role="alert">
          {attach.error}
        </p>
      )}
    </section>
  );
}

function TicketDetail({ ticket, typed, analysis, onAnalyze, onClose, chat, onChatSend, onChatRetry, onChatUpdate }) {
  const extras = Object.entries(ticket.other_fields);
  return (
    <aside className="detail" aria-label="Ticket detail">
      <div className="detail-head">
        <span className="ticket-id">{ticket.id}</span>
        <span className="faint small">{typed ? "Typed ticket" : `Excel row ${ticket.row}`}</span>
        <button type="button" className="close" onClick={onClose} aria-label="Close detail">
          ×
        </button>
      </div>
      <h2>{ticket.subject || <span className="muted">(no subject)</span>}</h2>
      <h3 className="kicker">Description</h3>
      <p className="description">{ticket.description || <span className="muted">(no description)</span>}</p>
      {ticket.images?.length > 0 && (
        <>
          <h3 className="kicker">Screenshots</h3>
          <Thumbnails images={ticket.images} />
        </>
      )}
      {extras.length > 0 && (
        <>
          <h3 className="kicker">Other fields</h3>
          <dl className="fields">
            {extras.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </>
      )}
      <h3 className="kicker">AI solution</h3>
      <AnalysisView state={analysis} onAnalyze={onAnalyze} />
      {(analysis?.status === "done" || chat?.messages.length > 0) && (
        <ChatView
          key={ticket.row}
          ticket={ticket}
          chat={chat}
          onSend={onChatSend}
          onRetry={onChatRetry}
          onUpdate={onChatUpdate}
        />
      )}
    </aside>
  );
}

// The two ways to bring tickets in, and the views for admin (the backend checks this too). Each way keeps its own list, so switching never loses work.
const MODES = [
  { id: "file", label: "Upload a file" },
  { id: "typed", label: "Type a ticket" },
  { id: "sops", label: "SOP library", admin: true },
  { id: "sync", label: "SOP sync", admin: true },
  { id: "components", label: "Reusable components", admin: true },
  { id: "component-sync", label: "Component sync", admin: true },
];

function ModeSwitch({ modes, mode, onChange }) {
  return (
    <div className="mode-switch" role="group" aria-label="View">
      {modes.map((m) => (
        <button
          key={m.id}
          type="button"
          className={`mode-btn ${mode === m.id ? "active" : ""}`}
          aria-pressed={mode === m.id}
          onClick={() => onChange(m.id)}
        >
          {m.label}
        </button>
      ))}
    </div>
  );
}

// Typed tickets are shown and exported like an uploaded file with this name.
const TYPED_RESULT = {
  file_name: "Typed tickets.xlsx",
  sheet: "Typed tickets",
  sheets: [],
  tickets: [],
  warnings: [],
};

// ---- Screenshots on typed tickets. The backend accepts the same types and limits.
const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
const MAX_IMAGES = 5;
const MAX_IMAGE_BYTES = 3_750_000; // per image, after scaling down
const MAX_EDGE = 1568; // the AI scales larger images down anyway; sending less is faster

const imageSrc = (img) => `data:${img.media_type};base64,${img.data}`;

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

// Scales a large screenshot down to MAX_EDGE on its long side. Returns null to keep the original
// (small enough already, a GIF, or the browser can't do it).
async function shrink(file) {
  if (typeof createImageBitmap !== "function" || file.type === "image/gif") return null;
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
    if (scale === 1 && file.size <= MAX_IMAGE_BYTES) return null;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const encode = (type, quality) => new Promise((resolve) => canvas.toBlob(resolve, type, quality));
    // PNG keeps screenshot text sharp; fall back to JPEG if it is still too big.
    let blob = await encode(file.type === "image/png" ? "image/png" : "image/jpeg", 0.9);
    if (blob && blob.size > MAX_IMAGE_BYTES) blob = await encode("image/jpeg", 0.85);
    return blob;
  } catch {
    return null;
  }
}

// File -> { name, media_type, data } as the backend expects, or throws a message for the user.
async function readImage(file, index) {
  const name = file.name && file.name !== "image.png" ? file.name : `screenshot-${index}.png`;
  if (!IMAGE_TYPES.includes(file.type)) throw new Error(`${name} is not a PNG, JPEG, GIF or WebP image.`);
  const blob = (await shrink(file)) ?? file;
  if (blob.size > MAX_IMAGE_BYTES) throw new Error(`${name} is too large (over 3.75 MB, even scaled down).`);
  return { name, media_type: blob.type || file.type, data: await blobToBase64(blob) };
}

function Thumbnails({ images, onRemove }) {
  return (
    <ul className="thumbs" aria-label="Screenshots">
      {images.map((img, i) => (
        <li key={`${img.name}-${i}`} className="thumb">
          <a href={imageSrc(img)} target="_blank" rel="noreferrer" title={img.name}>
            <img src={imageSrc(img)} alt={img.name} />
          </a>
          {onRemove && (
            <button type="button" className="thumb-remove" aria-label={`Remove ${img.name}`} onClick={() => onRemove(i)}>
              ×
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

// Screenshots being attached to something (a new ticket or a chat message): paste, drop or pick.
// room: how many more fit (the backend allows 5 per ticket or message, 10 per ticket and its chat).
function useAttachments(room, where) {
  const [images, setImages] = useState([]);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const left = Math.max(0, room - images.length);

  const add = async (files) => {
    const list = [...files].filter((f) => f.type.startsWith("image/"));
    if (list.length === 0) return;
    setError("");
    if (left === 0) {
      setError(`No more screenshots fit on ${where}.`);
      return;
    }
    setReading(true);
    const added = [];
    const problems = [];
    for (const [i, file] of list.slice(0, left).entries()) {
      try {
        added.push(await readImage(file, images.length + i + 1));
      } catch (e) {
        problems.push(e.message);
      }
    }
    if (list.length > left) problems.push(`Only ${room} screenshots fit on ${where}; the rest were left out.`);
    setImages((prev) => [...prev, ...added].slice(0, room));
    setError(problems.join(" "));
    setReading(false);
  };

  // Props for the element that takes pasted and dropped screenshots. Pasted text still pastes.
  const dropTarget = {
    onPaste: (e) => {
      const files = [...(e.clipboardData?.files ?? [])].filter((f) => f.type.startsWith("image/"));
      if (files.length === 0) return;
      if (!e.clipboardData.getData("text/plain")) e.preventDefault();
      add(files);
    },
    onDragOver: (e) => {
      e.preventDefault();
      setDragging(true);
    },
    onDragLeave: () => setDragging(false),
    onDrop: (e) => {
      e.preventDefault();
      setDragging(false);
      add(e.dataTransfer.files);
    },
  };

  const remove = (index) => setImages((prev) => prev.filter((_, k) => k !== index));
  const clear = () => {
    setImages([]);
    setError("");
  };
  return { images, error, reading, dragging, left, add, remove, clear, dropTarget };
}

// The hidden file picker plus its "Add screenshots" button.
function ScreenshotPicker({ attach, label = "Add screenshots", className = "btn btn-ghost" }) {
  const pickerRef = useRef(null);
  return (
    <>
      <button
        type="button"
        className={className}
        onClick={() => pickerRef.current.click()}
        disabled={attach.reading || attach.left === 0}
      >
        {attach.reading ? "Adding…" : label}
      </button>
      <input
        ref={pickerRef}
        type="file"
        accept={IMAGE_TYPES.join(",")}
        multiple
        hidden
        aria-label="Screenshot files"
        onChange={(e) => {
          attach.add(e.target.files);
          e.target.value = "";
        }}
      />
    </>
  );
}

function TicketForm({ onSubmit }) {
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const attach = useAttachments(MAX_IMAGES, "one ticket");
  const { images } = attach;
  const ready = (subject.trim() || description.trim() || images.length > 0) && !attach.reading;

  const submit = (e) => {
    e.preventDefault();
    if (!ready) return;
    onSubmit(subject.trim(), description.trim(), images);
    setSubject("");
    setDescription("");
    attach.clear();
  };

  return (
    <form
      className={`ticket-form ${attach.dragging ? "dragging" : ""}`}
      onSubmit={submit}
      {...attach.dropTarget}
      aria-label="New ticket"
    >
      <label className="label" htmlFor="new-subject">
        Subject
      </label>
      <input
        id="new-subject"
        value={subject}
        placeholder="e.g. Problem with PO Extract"
        maxLength={1000}
        onChange={(e) => setSubject(e.target.value)}
      />
      <label className="label" htmlFor="new-description">
        Description
      </label>
      <textarea
        id="new-description"
        rows={5}
        value={description}
        placeholder="What happened, error messages, order or PO numbers… or paste a screenshot here (Ctrl+V)."
        maxLength={20000}
        onChange={(e) => setDescription(e.target.value)}
      />
      {(images.length > 0 || attach.reading) && (
        <div className="shot-zone">
          {images.length > 0 && <Thumbnails images={images} onRemove={attach.remove} />}
          {attach.reading && <span className="hint">Adding screenshot…</span>}
        </div>
      )}
      {attach.error && (
        <p className="callout callout-danger small" role="alert">
          {attach.error}
        </p>
      )}
      <div className="ticket-form-actions">
        <button type="submit" className="btn btn-primary" disabled={!ready}>
          Analyse ticket
        </button>
        <span className="hint">
          Give a subject, a description, screenshots or any mix. Each ticket is added to the list below.
        </span>
      </div>
    </form>
  );
}

// One list of tickets with its AI answers, search, selection, "Analyse all" and export.
function useWorkspace(onAuthRequired, setError) {
  const [result, setResult] = useState(null);
  const [query, setQuery] = useState("");
  const [selectedRow, setSelectedRow] = useState(null);
  const [analyses, setAnalyses] = useState({}); // row -> { status, data?, error? }
  const [batch, setBatch] = useState(null); // { done, total } while "Analyse all" runs
  const batchRun = useRef(0); // changes on cancel / new file, so a running batch stops
  const [exporting, setExporting] = useState(false);
  // row -> { messages: [{ role: "user" | "assistant" | "note", content, images }], status, error, failed }
  const [chats, setChats] = useState({});
  const generation = useRef(0); // changes when the list is replaced, so late chat answers are dropped

  const replace = (data) => {
    batchRun.current += 1;
    generation.current += 1;
    setBatch(null);
    setResult(data);
    setAnalyses({});
    setChats({});
    setQuery("");
    setSelectedRow(null);
  };

  const setChat = (row, chat) => setChats((prev) => ({ ...prev, [row]: chat }));
  // What the backend gets: the real turns only, not the "solution updated" notes.
  const forAI = (messages) =>
    messages.filter((m) => m.role !== "note").map(({ role, content, images }) => ({ role, content, images: images ?? [] }));

  const askChat = async (ticket, messages) => {
    const gen = generation.current;
    const solved = analyses[ticket.row];
    if (solved?.status !== "done") {
      setChat(ticket.row, { messages, status: "error", failed: "send", error: "Get the solution first, then try again." });
      return;
    }
    setChat(ticket.row, { messages, status: "sending" });
    try {
      const { analysis, components = [] } = solved.data;
      const answer = await chatAboutTicket(ticket, analysis, components, forAI(messages));
      if (gen !== generation.current) return;
      setChat(ticket.row, { messages: [...messages, { role: "assistant", content: answer.reply }], status: "idle" });
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired();
      if (gen !== generation.current) return;
      setChat(ticket.row, { messages, status: "error", failed: "send", error: e.message });
    }
  };

  const sendChat = (ticket, content, images) =>
    askChat(ticket, [...(chats[ticket.row]?.messages ?? []), { role: "user", content, images }]);

  // After a failed answer the analyst's message is still last: ask again.
  const retryChat = (ticket) => askChat(ticket, chats[ticket.row].messages);

  // Rewrites the solution from the conversation. On failure the old solution stays.
  const updateFromChat = async (ticket) => {
    const gen = generation.current;
    const { messages } = chats[ticket.row];
    setChat(ticket.row, { messages, status: "updating" });
    try {
      const data = await analyzeTicket(ticket, forAI(messages));
      if (gen !== generation.current) return;
      setAnalyses((prev) => ({ ...prev, [ticket.row]: { status: "done", data } }));
      setChat(ticket.row, {
        messages: [...messages, { role: "note", content: "Solution updated from this chat." }],
        status: "idle",
      });
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired();
      if (gen !== generation.current) return;
      setChat(ticket.row, { messages, status: "error", failed: "update", error: `The solution was not updated: ${e.message}` });
    }
  };

  const runAnalysis = async (ticket, run) => {
    setAnalyses((prev) => ({ ...prev, [ticket.row]: { status: "loading" } }));
    let next;
    try {
      next = { status: "done", data: await analyzeTicket(ticket) };
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired();
      next = { status: "error", error: e.message };
    }
    // Ignore answers for a file that has since been replaced.
    if (run === undefined || run === batchRun.current) {
      setAnalyses((prev) => ({ ...prev, [ticket.row]: next }));
    }
    return next.status;
  };

  const analyzeAll = async () => {
    const run = ++batchRun.current;
    // Already-solved tickets are skipped; failed ones are retried.
    const queue = result.tickets.filter((t) => analyses[t.row]?.status !== "done");
    const total = queue.length;
    let done = 0;
    setBatch({ done, total });
    const worker = async () => {
      while (queue.length && run === batchRun.current) {
        await runAnalysis(queue.shift(), run);
        done += 1;
        if (run === batchRun.current) setBatch({ done, total });
      }
    };
    await Promise.all(Array.from({ length: PARALLEL_REQUESTS }, worker));
    if (run === batchRun.current) setBatch(null);
  };

  const cancelBatch = () => {
    batchRun.current += 1;
    setBatch(null);
    setAnalyses((prev) =>
      Object.fromEntries(Object.entries(prev).filter(([, state]) => state.status !== "loading")),
    );
  };

  const downloadExcel = async () => {
    setExporting(true);
    setError("");
    try {
      const items = result.tickets.map(({ images = [], ...t }) => ({
        // Screenshots are not put in the workbook; their names are, so the reader knows they existed.
        ticket: images.length ? { ...t, other_fields: { ...t.other_fields, Screenshots: images.map((i) => i.name).join(", ") } } : t,
        result: analyses[t.row]?.status === "done" ? analyses[t.row].data : null,
      }));
      const blob = await exportExcel(result.file_name, result.sheet, items);
      saveBlob(blob, `${result.file_name.replace(/\.[^.]+$/, "")} - AI solutions.xlsx`);
    } catch (e) {
      if (e instanceof AuthRequiredError) onAuthRequired();
      setError(e.message);
    } finally {
      setExporting(false);
    }
  };

  return {
    result, setResult, replace, query, setQuery, selectedRow, setSelectedRow,
    analyses, batch, batchRun, runAnalysis, analyzeAll, cancelBatch, exporting, downloadExcel,
    chats, sendChat, retryChat, updateFromChat,
  };
}

// Signing out starts the page afresh, so that the next person doesn't see the previous one's tickets.
export default function App() {
  const [session, setSession] = useState(0);
  return (
    <TicketApp
      key={session}
      onSignOut={() => {
        logout();
        setSession((n) => n + 1);
      }}
    />
  );
}

function TicketApp({ onSignOut }) {
  const [file, setFile] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [aiStatus, setAIStatus] = useState(null);
  const [me, setMe] = useState(null); // { role, sign_in_required }; null = not known yet
  const [chosenMode, setMode] = useState("file"); // "file" | "typed" | "sops" | "sync" | "components" | "component-sync"
  const modes = MODES.filter((m) => !m.admin || me?.role === "admin");
  const mode = modes.some((m) => m.id === chosenMode) ? chosenMode : "file";

  const [needsSignIn, setNeedsSignIn] = useState(false);
  const fileWs = useWorkspace(() => setNeedsSignIn(true), setError);
  const typedWs = useWorkspace(() => setNeedsSignIn(true), setError);
  const ws = mode === "typed" ? typedWs : fileWs;
  const { result, analyses, batch, batchRun, query, setQuery, selectedRow, setSelectedRow } = ws;
  const [theme, setTheme] = useState(initialTheme);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    saveTheme(theme);
  }, [theme]);

  useEffect(() => {
    loadStatus();
  }, []);

  // Also tells us whether sign-in is needed: the backend answers 401 when a password is set.
  function loadStatus() {
    getMe()
      .then((who) => {
        setMe(who);
        setNeedsSignIn(false);
        return getAIStatus().then(setAIStatus);
      })
      .catch((e) => (e instanceof AuthRequiredError ? setNeedsSignIn(true) : setAIStatus(null)));
  }

  const load = async (newFile, sheet) => {
    setBusy(true);
    setError("");
    try {
      const data = await readExcel(newFile, sheet);
      setFile(newFile);
      fileWs.replace(data);
    } catch (e) {
      if (e instanceof AuthRequiredError) setNeedsSignIn(true);
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  // A typed ticket joins the typed list, opens in the detail panel and is analysed at once.
  const addTypedTicket = (subject, description, images = []) => {
    const base = typedWs.result ?? TYPED_RESULT;
    const last = base.tickets[base.tickets.length - 1];
    const row = last ? last.row + 1 : 1;
    const ticket = { row, id: `M-${String(row).padStart(4, "0")}`, subject, description, other_fields: {}, images };
    setError("");
    typedWs.setResult({ ...base, tickets: [...base.tickets, ticket] });
    typedWs.setSelectedRow(row);
    typedWs.runAnalysis(ticket, typedWs.batchRun.current);
  };

  const switchMode = (next) => {
    setError("");
    setMode(next);
  };

  const visible = useMemo(
    () => (result ? result.tickets.filter((t) => matches(t, analyses[t.row], query)) : []),
    [result, analyses, query],
  );
  const selected = result?.tickets.find((t) => t.row === selectedRow) ?? null;
  const analysedCount = Object.values(analyses).filter((a) => a.status === "done").length;

  const urgentCount = Object.values(analyses).filter(
    (a) => a.status === "done" && ["High", "Critical"].includes(a.data.analysis.priority),
  ).length;
  const reuseCount = Object.values(analyses).filter(
    (a) => a.status === "done" && a.data.analysis.suggested_components?.length > 0,
  ).length;

  return (
    <>
      <header className="topbar">
        <div className="wordmark" aria-label="Doyensys">
          <span className="wm-box">
            <span className="wm-text">DOYENSYS</span>
          </span>
          <span className="wm-tag">VALUE INNOVATION</span>
        </div>
        <span className="topbar-divider" />
        <span className="context-chip">Data and Cloud Services · Ticket Resolution</span>
        <span className="spacer" />
        <ConnectionTests needsSignIn={needsSignIn} onAuthRequired={() => setNeedsSignIn(true)} />
        {me?.sign_in_required && !needsSignIn && (
          <>
            <span className="signed-in">
              Signed in as <strong>{me.role}</strong>
            </span>
            <button type="button" className="theme-toggle" onClick={onSignOut}>
              Sign out
            </button>
          </>
        )}
        <ThemeToggle theme={theme} onChange={setTheme} />
      </header>

      <section className="hero">
        <div className="hero-inner">
          <div className="hero-text">
            <p className="eyebrow eyebrow-dark">AI ticket resolution</p>
            <h1>Tickets in. Fixes out.</h1>
            <p className="lead">Each ticket gets a priority, a likely root cause and the steps to fix it.</p>
          </div>
          <dl className="stat-strip" aria-label="Key numbers">
            <Stat label="Tickets" value={result?.tickets.length} />
            <Stat label="Analysed" value={result ? analysedCount : undefined} />
            <Stat label="High or critical" value={result ? urgentCount : undefined} />
            <Stat label="Reuse suggested" value={result ? reuseCount : undefined} />
            <Stat label="Warnings" value={result?.warnings.length} />
          </dl>
        </div>
      </section>

      {needsSignIn ? (
        <main className="work">
          <SignIn
            onSignedIn={() => {
              setError("");
              loadStatus();
            }}
          />
        </main>
      ) : (
      <main className="work">
      {aiStatus?.mode === "demo" && (
        <p className="callout callout-warning">
          <strong>Demo mode:</strong> answers are sample text, not real AI. {aiStatus.reason}
        </p>
      )}

      <ModeSwitch modes={modes} mode={mode} onChange={switchMode} />

      {mode === "file" && <UploadZone onFile={(f) => load(f)} busy={busy} compact={!!result} />}
      {mode === "typed" && <TicketForm onSubmit={addTypedTicket} />}
      {mode === "sops" && <SopLibrary onAuthRequired={() => setNeedsSignIn(true)} />}
      {mode === "sync" && <SopSync onAuthRequired={() => setNeedsSignIn(true)} />}
      {mode === "component-sync" && <ComponentSync onAuthRequired={() => setNeedsSignIn(true)} />}
      {mode === "components" && (
        <Suspense fallback={<p className="muted">Loading…</p>}>
          <ComponentLibrary onAuthRequired={() => setNeedsSignIn(true)} />
        </Suspense>
      )}

      {error && (
        <div className="callout callout-danger" role="alert">
          {error}
        </div>
      )}

      {(mode === "file" || mode === "typed") && result && (
        <>
          {mode === "file" && (
            <Summary result={result} busy={busy || !!batch} onSheet={(sheet) => load(file, sheet)} />
          )}

          {result.warnings.length > 0 && (
            <ul className="callout callout-warning warnings" aria-label="Warnings">
              {result.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}

          <div className="toolbar">
            <input
              type="search"
              placeholder="Search tickets…"
              aria-label="Search tickets"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <span className="muted">
              Showing {visible.length} of {result.tickets.length}
            </span>
            <span className="spacer" />
            {batch ? (
              <>
                <progress max={batch.total} value={batch.done} aria-label="Analysis progress" />
                <span>
                  Analysing {batch.done} of {batch.total}
                </span>
                <button type="button" className="btn btn-ghost" onClick={ws.cancelBatch}>
                  Cancel
                </button>
              </>
            ) : (
              <>
                <span className="muted">
                  {analysedCount} of {result.tickets.length} analysed
                </span>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={ws.analyzeAll}
                  disabled={result.tickets.length === 0 || analysedCount === result.tickets.length}
                >
                  Analyse all
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={ws.downloadExcel}
                  disabled={ws.exporting || analysedCount === 0}
                  title={analysedCount === 0 ? "Analyse at least one ticket first" : "Download tickets with their AI solutions"}
                >
                  {ws.exporting ? "Exporting…" : "Export to Excel"}
                </button>
              </>
            )}
          </div>

          <div className={`content ${selected ? "with-detail" : ""}`}>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID</th>
                    <th>Subject</th>
                    <th>Description</th>
                    <th>AI</th>
                    {mode === "file" && <th className="num">Row</th>}
                  </tr>
                </thead>
                <tbody>
                  {visible.map((t) => (
                    <tr
                      key={t.row}
                      className={t.row === selectedRow ? "selected" : ""}
                      onClick={() => setSelectedRow(t.row)}
                      tabIndex={0}
                      onKeyDown={(e) => e.key === "Enter" && setSelectedRow(t.row)}
                    >
                      <td className="ticket-id">{t.id}</td>
                      <td>
                        {t.subject || (t.images?.length > 0 && <span className="muted">(screenshot only)</span>)}
                        {t.images?.length > 0 && (
                          <span className="pill shot-count" title="Screenshots attached">
                            🖼 {t.images.length}
                          </span>
                        )}
                      </td>
                      <td className="muted">{preview(t.description)}</td>
                      <td>
                        <AICell state={analyses[t.row]} />
                      </td>
                      {mode === "file" && <td className="num">{t.row}</td>}
                    </tr>
                  ))}
                </tbody>
              </table>
              {visible.length === 0 && <p className="empty">No tickets match your search.</p>}
            </div>
            {selected && (
              <TicketDetail
                ticket={selected}
                typed={mode === "typed"}
                analysis={analyses[selected.row]}
                onAnalyze={() => ws.runAnalysis(selected, batchRun.current)}
                chat={ws.chats[selected.row]}
                onChatSend={(content, images) => ws.sendChat(selected, content, images)}
                onChatRetry={() => ws.retryChat(selected)}
                onChatUpdate={() => ws.updateFromChat(selected)}
                onClose={() => setSelectedRow(null)}
              />
            )}
          </div>
        </>
      )}
      </main>
      )}
    </>
  );
}
