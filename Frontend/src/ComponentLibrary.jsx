import { useEffect, useRef, useState } from "react";
import {
  AuthRequiredError,
  downloadComponentFile,
  downloadComponentZip,
  getComponentFile,
  getComponentStats,
  searchComponents,
} from "./api.js";
import CodePreview from "./CodePreview.jsx";
import { saveBlob } from "./files.js";

const PAGE_SIZE = 15;
const NO_FILTERS = { type: "", status: "", module: "" };
const EXAMPLES = [
  ["concurrent program", "Jobs that run in the background"],
  ["AP invoice interface", "Supplier invoices into Payables"],
  ["XML publisher report", "Report templates and data"],
  ["PO approval workflow", "Purchase order approvals"],
  ["AR receipt", "Customer receipts in Receivables"],
];
const STATUS_STYLE = {
  APPROVED: "pill-ok",
  COMPLETED: "pill-ok",
  PENDING: "priority-medium",
  PICKED: "priority-medium",
  RESUBMIT: "priority-high",
  REJECTED: "pill-danger",
};
const TEXT_NOTES = {
  strings: "This is a binary file: only its readable parts are shown.",
  too_large: "This file is too large to read: only its name and details can be searched.",
  empty: "This file is empty.",
};

const number = (n) => n.toLocaleString("en-US");
const words = (text) => (text || "").toLowerCase().replace(/(^|[^a-z])([a-z])/g, (_, before, c) => before + c.toUpperCase());

function size(bytes) {
  if (bytes == null) return "–";
  if (bytes < 1024) return `${bytes} B`;
  return bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function FileBadge({ name }) {
  const extension = name.includes(".") ? name.split(".").pop().slice(0, 5) : "file";
  const kind = { doc: "docx", ppt: "pptx", xls: "xlsx", csv: "xlsx" }[extension.toLowerCase()] ?? extension.toLowerCase();
  return <span className={`file-type type-${kind}`}>{extension.toUpperCase()}</span>;
}

function Status({ status }) {
  return status ? <span className={`pill ${STATUS_STYLE[status] ?? ""}`}>{words(status)}</span> : null;
}

// The backend puts \u0002 and \u0003 around the words that were found.
function Snippet({ text }) {
  const parts = text.replace(/\s+/g, " ").split(/\u0002([^\u0003]*)\u0003/);
  return parts.map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part));
}

function advice(status) {
  if (status === "APPROVED" || status === "COMPLETED")
    return ["Approved for reuse", "Download the file and adapt it to your project."];
  if (status === "REJECTED")
    return ["Rejected in review", "Don't reuse it as it is. Ask the component owner what must be fixed first."];
  return [`Not approved yet (${words(status) || "No status"})`, "Review it carefully before you reuse it."];
}

function SearchIcon() {
  return (
    <svg className="search-icon" viewBox="0 0 20 20" width="20" height="20" aria-hidden="true">
      <circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="2" />
      <path d="m13 13 4.5 4.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}

function Totals({ stats }) {
  const share = stats.components ? Math.round((100 * stats.approved) / stats.components) : 0;
  const tiles = [
    ["Components", number(stats.components)],
    ["Files", number(stats.files)],
    ["Approved for reuse", number(stats.approved), `${share}%`],
  ];
  return (
    <dl className="library-totals" aria-label="Library size">
      {tiles.map(([label, value, note]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>
            {value}
            {note && <span className="pill pill-ok">{note}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function FilterSelect({ label, any, options, value, onChange }) {
  return (
    <div className="filter-group">
      <span className="filter-label" aria-hidden="true">
        {label}
      </span>
      <select aria-label={label} className={value ? "active" : ""} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{any}</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label} ({number(o.count)})
          </option>
        ))}
      </select>
    </div>
  );
}

function Filters({ stats, filters, waiting, onChange }) {
  const set = (name, value) => onChange({ ...filters, [name]: value });
  const active = Object.values(filters).filter(Boolean).length;
  return (
    <div className="component-filters">
      <div className="filter-group" role="group" aria-label="File type">
        <span className="filter-label" aria-hidden="true">
          File type
        </span>
        <div className="filter-chips">
          {stats.types.map(({ value, count }) => (
            <button
              key={value}
              type="button"
              className={`chip ${filters.type === value ? "active" : ""}`}
              aria-pressed={filters.type === value}
              onClick={() => set("type", filters.type === value ? "" : value)}
            >
              {words(value)} <span className="chip-count">{number(count)}</span>
            </button>
          ))}
        </div>
      </div>
      <FilterSelect
        label="Status"
        any="Any status"
        options={stats.statuses.map((s) => ({ ...s, label: words(s.value) }))}
        value={filters.status}
        onChange={(v) => set("status", v)}
      />
      <FilterSelect
        label="Module"
        any="Any module"
        options={stats.modules.map((m) => ({ ...m, label: m.value }))}
        value={filters.module}
        onChange={(v) => set("module", v)}
      />
      {active > 0 && (
        <p className="filter-state small">
          <span className="muted">
            {active} {active === 1 ? "filter" : "filters"} on{waiting && ". Enter a search to see matches."}
          </span>
          <button type="button" className="link" onClick={() => onChange(NO_FILTERS)}>
            Clear filters
          </button>
        </p>
      )}
    </div>
  );
}
function Detail({ file, onOpen, onClose, onFail }) {
  const [tab, setTab] = useState("contents");
  const [busy, setBusy] = useState(""); // "file" | "zip" while downloading
  const [heading, hint] = advice(file.comp_status);
  const others = file.other_files;
  const keywords = (file.comp_keywords || "").split(/[;,]/).map((k) => k.trim()).filter(Boolean);
  const note =
    TEXT_NOTES[file.extract_status] ??
    (file.extract_status?.startsWith("error") ? "This file could not be read completely, so the text is not complete." : "");
  const facts = [
    ["Status", words(file.comp_status)],
    ["Type", file.comp_type],
    ["Module", file.module],
    ["Attachment", words(file.attachment_type)],
    ["File size", size(file.blob_bytes)],
    ["Component", `#${file.component_id}`],
  ];

  const download = async (what, get, name) => {
    setBusy(what);
    try {
      saveBlob(await get(), name);
    } catch (e) {
      onFail(e);
    } finally {
      setBusy("");
    }
  };

  return (
    <>
      <div className="detail-head">
        <FileBadge name={file.file_name} />
        <Status status={file.comp_status} />
        <button type="button" className="close" onClick={onClose} aria-label="Close component">
          ×
        </button>
      </div>
      <h2>{file.comp_name}</h2>
      <p className="muted small component-file">{file.file_name}</p>
      <div className="so-what">
        <strong>{heading}</strong>
        <p>{hint}</p>
      </div>
      <div className="component-downloads">
        {file.blob_bytes > 0 ? (
          <button
            type="button"
            className="btn btn-primary btn-small"
            disabled={!!busy}
            onClick={() => download("file", () => downloadComponentFile(file.id), file.file_name)}
          >
            {busy === "file" ? "Downloading…" : `Download file (${size(file.blob_bytes)})`}
          </button>
        ) : (
          <span className="muted small">No file is stored for this entry.</span>
        )}
        {others.length > 0 && (
          <button
            type="button"
            className="btn btn-ghost btn-small"
            disabled={!!busy}
            onClick={() => download("zip", () => downloadComponentZip(file.component_id), `component_${file.component_id}_files.zip`)}
          >
            {busy === "zip" ? "Making the ZIP…" : `Download all ${others.length + 1} files as ZIP`}
          </button>
        )}
      </div>
      <h3 className="kicker">Details</h3>
      <dl className="fields">
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value || "–"}</dd>
          </div>
        ))}
      </dl>
      {file.comp_description?.trim() && (
        <>
          <h3 className="kicker">Description</h3>
          <p className="description">{file.comp_description.trim()}</p>
        </>
      )}
      {keywords.length > 0 && (
        <>
          <h3 className="kicker">Keywords</h3>
          <div className="component-pills">
            {keywords.map((k, i) => (
              <span key={i} className="pill">
                {k}
              </span>
            ))}
          </div>
        </>
      )}
      <div className="component-tabs mode-switch" role="group" aria-label="File views">
        {[
          ["contents", "Contents"],
          ["others", `Other files (${others.length})`],
        ].map(([id, label]) => (
          <button key={id} type="button" className={`mode-btn ${tab === id ? "active" : ""}`} aria-pressed={tab === id} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>
      {tab === "contents" ? (
        <>
          {note && <p className="muted small">{note}</p>}
          {file.preview ? <CodePreview text={file.preview} fileName={file.file_name} /> : <p className="muted small">No text to show.</p>}
          {file.preview_truncated && <p className="muted small">Only the beginning is shown. Download the file to see all of it.</p>}
        </>
      ) : others.length === 0 ? (
        <p className="muted small">This component has no other files.</p>
      ) : (
        <ul className="sync-list">
          {others.map((o) => (
            <li key={o.id}>
              <span className="sync-file">
                <strong>{o.file_name}</strong>
                <span className="muted small">
                  {words(o.attachment_type)} · {size(o.blob_bytes)}
                </span>
              </span>
              <button type="button" className="btn btn-ghost btn-small" onClick={() => onOpen(o.id)} aria-label={`View ${o.file_name}`}>
                View
              </button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

// The company's reusable components: search with filters, details, contents and downloads.
export default function ComponentLibrary({ onAuthRequired }) {
  const [stats, setStats] = useState(null);
  const [text, setText] = useState(""); // what is typed
  const [request, setRequest] = useState({ query: "", filters: NO_FILTERS, page: 1 }); // what is searched for
  const [found, setFound] = useState(null);
  const [searching, setSearching] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const [file, setFile] = useState(null);
  const [error, setError] = useState("");
  const listRef = useRef(null);
  const { query, filters, page } = request;

  const fail = (e) => {
    if (e instanceof AuthRequiredError) onAuthRequired();
    setError(e.message);
  };

  useEffect(() => {
    getComponentStats().then(setStats).catch(fail);
  }, []);

  useEffect(() => {
    if (!query) return undefined;
    let current = true; // answers to an older search are ignored
    setSearching(true);
    setError("");
    searchComponents({ q: query, ...filters, page, size: PAGE_SIZE })
      .then((data) => {
        if (!current) return;
        setFound({ ...data, query });
        if (listRef.current) listRef.current.scrollTop = 0;
      })
      .catch((e) => {
        if (!current) return;
        setFound(null);
        fail(e);
      })
      .finally(() => current && setSearching(false));
    return () => {
      current = false;
    };
  }, [request]);

  useEffect(() => {
    setFile(null);
    if (!selectedId) return undefined;
    let current = true;
    const onKey = (e) => e.key === "Escape" && setSelectedId(null);
    window.addEventListener("keydown", onKey);
    getComponentFile(selectedId)
      .then((data) => current && setFile(data))
      .catch((e) => {
        if (!current) return;
        setSelectedId(null);
        fail(e);
      });
    return () => {
      current = false;
      window.removeEventListener("keydown", onKey);
    };
  }, [selectedId]);

  const search = (next) => {
    setSelectedId(null);
    setRequest((r) => ({ ...r, page: 1, ...next }));
  };
  const start = (q) => {
    setText(q);
    if (!q) setFound(null);
    search({ query: q });
  };
  const pages = found ? Math.ceil(found.total / PAGE_SIZE) : 0;

  return (
    <section className="sync-card" aria-label="Component library">
      <div className="library-head">
        <div className="sync-title">
          <h2>Reusable components</h2>
          <p className="muted">Search by what it does, a table or package name, or a phrase in quotes.</p>
        </div>
        {stats && <Totals stats={stats} />}
      </div>
      {stats && (
        <>
          <form
            className="library-search"
            role="search"
            onSubmit={(e) => {
              e.preventDefault();
              start(text.trim());
            }}
          >
            <SearchIcon />
            <input
              type="search"
              placeholder='e.g. AP invoice interface, AP_INVOICES_ALL, "exchange rate"'
              aria-label="Search components"
              value={text}
              maxLength={500}
              onChange={(e) => setText(e.target.value)}
            />
            <button type="submit" className="btn btn-primary" disabled={searching}>
              {searching ? "Searching…" : "Search"}
            </button>
          </form>
          <Filters stats={stats} filters={filters} waiting={!query} onChange={(f) => search({ filters: f })} />
        </>
      )}
      {error && (
        <p className="callout callout-danger" role="alert">
          {error}
        </p>
      )}
      {!stats && !error && <p className="muted">Loading the components…</p>}

      {stats && !query && (
        <div className="component-examples">
          <h3>Start with a common search</h3>
          <div className="example-grid">
            {EXAMPLES.map(([example, about]) => (
              <button key={example} type="button" className="example-card" onClick={() => start(example)}>
                <strong>{example}</strong>
                <span className="muted small">{about}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {query && found && (
        <>
          <p className="muted small component-summary" role="status">
            {found.total === 0
              ? `No components match “${found.query}”. Try fewer or other words${Object.values(filters).some(Boolean) ? ", or clear the filters" : ""}.`
              : `${number(found.total)} files for “${found.query}”, best first.`}
            {found.mode === "OR" && " No file has all the words, so these have some of them or a similar meaning."}
            {found.mode === "MEANING" && " No file has these words, so these are similar in meaning."}
            {found.terms && ` Also searched for: ${found.terms}.`} {found.note}
          </p>
          {found.total > 0 && (
            <div className={`content ${selectedId ? "with-reader" : ""}`} aria-busy={searching}>
              <div className={selectedId ? "table-wrap" : undefined} ref={listRef}>
                <ul className={selectedId ? "sop-list" : "sop-grid component-grid"}>
                  {found.results.map((r) => (
                    <li key={r.id}>
                      <button
                        type="button"
                        className={`sop-card ${r.id === selectedId ? "selected" : ""}`}
                        aria-current={r.id === selectedId}
                        onClick={() => setSelectedId(r.id)}
                      >
                        <FileBadge name={r.file_name} />
                        <span className="sop-card-text">
                          <strong>{r.comp_name}</strong>
                          <span className="muted small">{r.file_name}</span>
                          {r.snippet && (
                            <span className="component-snippet small">
                              <Snippet text={r.snippet} />
                            </span>
                          )}
                          <span className="component-pills">
                            <Status status={r.comp_status} />
                            {[words(r.attachment_type), r.comp_type, r.module].filter(Boolean).map((t, i) => (
                              <span key={i} className="pill">
                                {t}
                              </span>
                            ))}
                          </span>
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
                {pages > 1 && (
                  <nav className="component-pages" aria-label="Result pages">
                    <button type="button" className="btn btn-ghost btn-small" disabled={page <= 1 || searching} onClick={() => setRequest({ ...request, page: page - 1 })}>
                      Previous
                    </button>
                    <span className="muted small">
                      Page {page} of {pages}
                    </span>
                    <button type="button" className="btn btn-ghost btn-small" disabled={page >= pages || searching} onClick={() => setRequest({ ...request, page: page + 1 })}>
                      Next
                    </button>
                  </nav>
                )}
              </div>
              {selectedId && (
                <article className="detail" aria-label="Component details">
                  {file ? (
                    <Detail key={file.id} file={file} onOpen={setSelectedId} onClose={() => setSelectedId(null)} onFail={fail} />
                  ) : (
                    <p className="muted">Opening the component…</p>
                  )}
                </article>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
