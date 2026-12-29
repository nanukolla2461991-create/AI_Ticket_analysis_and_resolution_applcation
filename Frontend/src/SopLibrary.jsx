import { useEffect, useRef, useState } from "react";
import { AuthRequiredError, downloadSop, getSop, searchSopPictures, searchSops } from "./api.js";
import { saveBlob } from "./files.js";

const SEARCH_DELAY = 250; // ms after the last key press

const FILE_TYPES = { docx: "Word", pptx: "PowerPoint", pdf: "PDF", xlsx: "Excel" };

function FileType({ fileName }) {
  const type = fileName.split(".").pop().toLowerCase();
  return FILE_TYPES[type] ? <span className={`file-type type-${type}`}>{FILE_TYPES[type]}</span> : null;
}

// All SOPs, searchable, with a reading pane. No AI is involved: the search runs on the backend.
export default function SopLibrary({ onAuthRequired }) {
  const [query, setQuery] = useState("");
  const [found, setFound] = useState(null); // { sops, total, synonyms, note }
  const [selectedId, setSelectedId] = useState(null);
  const [sop, setSop] = useState(null); // the open SOP, with its text
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [pictures, setPictures] = useState(null); // { matches, note } of a picture search
  const [comparing, setComparing] = useState(false);
  const pickerRef = useRef(null);

  const fail = (e) => {
    if (e instanceof AuthRequiredError) onAuthRequired();
    setError(e.message);
  };

  useEffect(() => {
    let current = true; // answers to an older search are ignored
    const timer = setTimeout(
      () => {
        searchSops(query.trim())
          .then((data) => {
            if (!current) return;
            setFound(data);
            setError("");
          })
          .catch((e) => current && fail(e));
      },
      query ? SEARCH_DELAY : 0,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [query]);

  useEffect(() => {
    if (!selectedId) return undefined;
    let current = true;
    setSop(null);
    getSop(selectedId)
      .then((data) => {
        if (!current) return;
        setSop(data);
        setError("");
      })
      .catch((e) => {
        if (!current) return;
        setSelectedId(null);
        fail(e);
      });
    return () => {
      current = false;
    };
  }, [selectedId]);

  const findSimilar = async (file) => {
    setComparing(true);
    setPictures(null);
    setError("");
    try {
      setPictures(await searchSopPictures(file));
    } catch (e) {
      fail(e);
    } finally {
      setComparing(false);
    }
  };

  const onPaste = (e) => {
    const picture = [...(e.clipboardData?.files ?? [])].find((f) => f.type.startsWith("image/"));
    if (!picture || comparing) return;
    e.preventDefault();
    findSimilar(picture);
  };

  const download = async () => {
    setDownloading(true);
    setError("");
    try {
      saveBlob(await downloadSop(sop.id), sop.file_name);
    } catch (e) {
      fail(e);
    } finally {
      setDownloading(false);
    }
  };

  // A search is listed best match first; without one, 2 comes before 10.
  const listed =
    found && !query.trim() ? [...found.sops].sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true })) : found?.sops;

  return (
    <section className="sync-card" aria-label="SOP library" onPaste={onPaste}>
      <div className="sync-title">
        <h2>SOP library</h2>
        {found && !found.note && (
          <span className="pill" role="status">
            Showing {found.sops.length} of {found.total}
          </span>
        )}
      </div>
      <p className="muted library-intro">
        Click an SOP to read it. To find one by picture, paste a screenshot here or choose a file.
      </p>
      <div className="toolbar">
        <input
          type="search"
          placeholder="Search SOPs, e.g. PO or customer forecast"
          aria-label="Search SOPs"
          value={query}
          maxLength={300}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button type="button" className="btn btn-ghost" onClick={() => pickerRef.current.click()} disabled={comparing}>
          {comparing ? "Comparing…" : "Find by screenshot"}
        </button>
        <input
          ref={pickerRef}
          type="file"
          accept="image/png,image/jpeg,image/gif,image/webp"
          hidden
          aria-label="Screenshot to compare"
          onChange={(e) => {
            if (e.target.files[0]) findSimilar(e.target.files[0]);
            e.target.value = "";
          }}
        />
      </div>
      {found?.synonyms.length > 0 && <p className="muted small">Also searched for: {found.synonyms.join(", ")}</p>}
      {error && (
        <p className="callout callout-danger" role="alert">
          {error}
        </p>
      )}
      {pictures && (
        <section className="picture-results" aria-label="Similar pictures">
          <div className="detail-head">
            <strong>SOPs with similar pictures</strong>
            <button type="button" className="close" onClick={() => setPictures(null)} aria-label="Close similar pictures">
              ×
            </button>
          </div>
          {pictures.matches.length === 0 ? (
            <p className="muted small">{pictures.note || "No SOP has a similar picture."}</p>
          ) : (
            <>
              <p className="muted small">Closest first. Many screens look alike, so check that it is the right one.</p>
              <ul className="picture-list">
                {pictures.matches.map((m) => (
                  <li key={m.id}>
                    <button type="button" className="sop-item" onClick={() => setSelectedId(m.id)}>
                      <img src={m.thumbnail} alt="" />
                      <strong>{m.name}</strong>
                      <span className="muted small">{Math.round(m.similarity * 100)}% similar</span>
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
      {found?.note && <p className="callout callout-warning">{found.note}</p>}
      {!found && !error && <p className="muted">Loading the SOPs…</p>}

      {found && !found.note && (
        <div className={`content ${selectedId ? "with-reader" : ""}`}>
          <div className={selectedId ? "table-wrap" : undefined}>
            {found.sops.length === 0 ? (
              <p className="empty">No SOPs match your search.</p>
            ) : (
              <ul className={selectedId ? "sop-list" : "sop-grid"}>
                {listed.map((s) => (
                  <li key={s.id}>
                    <button
                      type="button"
                      className={`sop-card ${s.id === selectedId ? "selected" : ""}`}
                      aria-current={s.id === selectedId}
                      onClick={() => setSelectedId(s.id)}
                    >
                      <FileType fileName={s.file_name} />
                      <span className="sop-card-text">
                        <strong>{s.name}</strong>
                        {s.snippet && <span className="muted small">{s.snippet}</span>}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          {selectedId && (
            <article className="detail" aria-label="SOP text">
              {sop ? (
                <>
                  <div className="detail-head">
                    <FileType fileName={sop.file_name} />
                    <button type="button" className="btn btn-primary btn-small" onClick={download} disabled={downloading}>
                      {downloading ? "Downloading…" : "Download file"}
                    </button>
                    <button type="button" className="close" onClick={() => setSelectedId(null)} aria-label="Close SOP">
                      ×
                    </button>
                  </div>
                  <h2>{sop.name}</h2>
                  <p className="muted small">Text only. Download the file to see its screenshots and layout.</p>
                  <p className="description sop-text">{sop.text}</p>
                </>
              ) : (
                <p className="muted">Opening the SOP…</p>
              )}
            </article>
          )}
        </div>
      )}
    </section>
  );
}
