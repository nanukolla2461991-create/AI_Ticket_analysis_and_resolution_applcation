import { useState } from "react";
import { getComponentSync, saveComponentSchedule, startComponentSync } from "./api.js";
import { SyncHistory, SyncSchedule } from "./SyncSchedule.jsx";
import { FileRow, Tile, useSync } from "./syncPage.jsx";

const KINDS = {
  new: { label: "New", pill: "pill-ok" },
  changed: { label: "Changed", pill: "priority-medium" },
  missing: { label: "Not in source", pill: "priority-high" },
};
const NOTES = { missing: "still in the app's tables" };
const SHOWN = 50; // files listed; the tiles count all of them

const size = (bytes) => (bytes < 1048576 ? "less than 1 MB" : `${Math.round(bytes / 1048576).toLocaleString()} MB`);

// Saves the components from where they are kept (PMS_LIVE) in the app's own tables. What will change is shown first.
export default function ComponentSync({ onAuthRequired }) {
  const { state, error, checking, run, check } = useSync(getComponentSync, onAuthRequired); // see getComponentSync
  const [starting, setStarting] = useState(false);
  const [removeMissing, setRemoveMissing] = useState(false);

  const { changes, last, progress } = state ?? {};
  const counts = changes?.counts;
  const toSave = counts ? counts.new + counts.changed : 0;
  const missing = changes?.missing ?? [];
  const removing = removeMissing && missing.length > 0;
  const busy = !!state?.running || starting;
  const files = changes ? Object.keys(KINDS).flatMap((kind) => changes[kind].map((f) => ({ ...f, kind }))) : [];
  const total = counts ? toSave + counts.missing : 0;
  const source = state?.source ?? "PMS_LIVE";

  const start = () =>
    run(async () => {
      await startComponentSync(removing ? missing.map((m) => m.id) : []);
      setRemoveMissing(false); // must be ticked again for another list
    }, setStarting);

  let status = null; // [pill colour, text]
  if (busy) status = ["priority-medium", "Synchronising…"];
  else if (state && !state.available) status = ["priority-high", "Not available"];
  else if (last?.state === "failed") status = ["pill-danger", "Last run failed"];
  else if (toSave > 0) status = ["priority-high", `${toSave.toLocaleString()} to save`];
  else if (missing.length > 0) status = ["priority-high", "Please check"];
  else if (changes) status = ["pill-ok", "Up to date"];

  return (
    <div className="sync-page">
      <section className="sync-card" aria-label="Component sync">
        <div className="sync-head">
          <div>
            <div className="sync-title">
              <h2>Synchronise reusable components</h2>
              {status && <span className={`pill ${status[0]}`}>{status[1]}</span>}
            </div>
            <p className="muted">
              Saves new and changed files from <code>{source}</code> in the app's own tables, where the app reads the
              components. {source} is only read, never changed.{" "}
              {state?.next_run
                ? "Press the button, or wait for the next scheduled run."
                : "Nothing changes until you press the button."}
            </p>
          </div>
          <div className="sync-actions">
            <button type="button" className="btn btn-ghost" onClick={check} disabled={busy || checking}>
              {checking && !busy ? "Checking…" : "Check again"}
            </button>
            {state?.available && (
              <button type="button" className="btn btn-primary" onClick={start} disabled={busy || checking || !(toSave || removing)}>
                {busy ? "Synchronising…" : "Synchronise now"}
              </button>
            )}
          </div>
        </div>

        {error && (
          <p className="callout callout-danger" role="alert">
            {error}
          </p>
        )}
        {last?.state === "failed" && !busy && (
          <p className="callout callout-danger" role="alert">
            The last synchronisation failed. {last.reason}
          </p>
        )}
        {state && !state.available && <p className="callout callout-warning">{state.reason}</p>}
        {!state && !error && <p className="muted">Comparing the components…</p>}
        {busy && (
          <div className="sync-busy" role="status">
            <progress aria-label="Synchronising" {...(progress ? { value: progress.done, max: progress.total } : {})} />
            <span className="muted">
              {progress
                ? `${progress.done.toLocaleString()} of ${progress.total.toLocaleString()} files. `
                : "Comparing the components… "}
              You can keep using the app.
            </span>
          </div>
        )}

        {changes && !busy && (
          <>
            <dl className="sync-tiles">
              <Tile label="Same in both places" value={counts.unchanged} tone="ok" />
              <Tile label="New" value={counts.new} tone="todo" />
              <Tile label="Changed" value={counts.changed} tone="todo" />
              <Tile label={`No longer in ${source}`} value={counts.missing} tone="todo" />
            </dl>

            {toSave === 0 && missing.length === 0 && (
              <p className="callout callout-ok">
                <strong>The components are up to date.</strong> There is nothing to save.
              </p>
            )}
            {toSave > 0 && (
              <p className="muted small">The files to save are {size(changes.bytes)} in all. Large files can take several minutes.</p>
            )}

            {total > 0 && (
              <>
                <p className="kicker">Files to look at</p>
                <ul className="sync-list">
                  {files.slice(0, SHOWN).map((f) => (
                    <FileRow
                      key={f.id}
                      kind={KINDS[f.kind]}
                      name={f.file_name}
                      note={[f.component, NOTES[f.kind]].filter(Boolean).join(" · ")}
                    />
                  ))}
                </ul>
                {total > SHOWN && <p className="muted small">and {(total - SHOWN).toLocaleString()} more</p>}
              </>
            )}
            {missing.length > 0 && (
              <label className="sync-remove">
                <input type="checkbox" checked={removeMissing} onChange={(e) => setRemoveMissing(e.target.checked)} />
                Also remove the {missing.length === 1 ? "file that is" : `${missing.length.toLocaleString()} files that are`} no
                longer in {source} from the app
              </label>
            )}
          </>
        )}

        {last?.state === "ready" && !busy && (
          <p className="sync-last muted small" role="status">
            Last synchronised {new Date(last.finished_at).toLocaleString()}: {last.stored} saved, {last.removed} removed,{" "}
            {last.unchanged} unchanged. The search shows the changes a few minutes later.
          </p>
        )}
      </section>
      {state?.schedule && (
        <SyncSchedule
          key={JSON.stringify(state.schedule)}
          what="components"
          schedule={state.schedule}
          nextRun={state.next_run}
          onSave={(schedule) => run(() => saveComponentSchedule(schedule), () => {})}
        />
      )}
      {state?.history && <SyncHistory runs={state.history} />}
    </div>
  );
}
