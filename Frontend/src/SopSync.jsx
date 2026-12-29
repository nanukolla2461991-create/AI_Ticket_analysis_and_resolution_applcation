import { useState } from "react";
import { getSopSync, saveSyncSchedule, startSopSync } from "./api.js";
import SopFolders from "./SopFolders.jsx";
import { SyncHistory, SyncSchedule } from "./SyncSchedule.jsx";
import { FileRow, Tile, useSync } from "./syncPage.jsx";

const KINDS = {
  new: { label: "New", pill: "pill-ok" },
  changed: { label: "Changed", pill: "priority-medium" },
  moved: { label: "Moved or renamed", pill: "priority-medium" },
  missing: { label: "Not in folder", pill: "priority-high" },
  unreadable: { label: "Skipped", pill: "" },
};

// Saves the SOP folders in Oracle when the user asks for it. What will change is shown first.
export default function SopSync({ onAuthRequired }) {
  const { state, error, checking, run, check } = useSync(getSopSync, onAuthRequired); // see getSopSync
  const [starting, setStarting] = useState(false);
  const [removeMissing, setRemoveMissing] = useState(false);
  const [unticked, setUnticked] = useState([]); // ids of the folders to leave out this time

  const running = !!state?.running;
  const nextRun = state?.next_run;
  const changes = state?.changes;
  const last = state?.last;
  const toSave = changes ? changes.new.length + changes.changed.length + changes.moved.length : 0;
  const missing = changes?.missing ?? [];
  const removing = removeMissing && missing.length > 0;
  const busy = running || starting;
  const usable = (state?.folders ?? []).filter((f) => f.active && f.found);
  const ticked = usable.filter((f) => !unticked.includes(f.id));
  const some = ticked.length < usable.length; // not all
  const isTicked = (file) => !some || ticked.some((f) => f.id === file.folder_id);
  const savingNow = changes ? [...changes.new, ...changes.changed, ...changes.moved].filter(isTicked).length : 0;
  const folderNote = (file) => {
    const path = usable.length > 1 && usable.find((f) => f.id === file.folder_id)?.path;
    return path && (isTicked(file) ? path : `${path} (not ticked)`);
  };
  const absent = (state?.folders ?? []).filter((f) => f.active && f.found === false);

  const start = () =>
    run(async () => {
      await startSopSync(removing ? missing.map((m) => m.id) : [], some ? ticked.map((f) => f.id) : undefined);
      setRemoveMissing(false); // must be ticked again for another list
    }, setStarting);

  let status = null; // [pill colour, text]
  if (busy) status = ["priority-medium", "Synchronising…"];
  else if (state && !state.available) status = ["priority-high", "Not available"];
  else if (last?.state === "failed") status = ["pill-danger", "Last run failed"];
  else if (changes && toSave > 0) status = ["priority-high", `${toSave} to save`];
  else if (changes && missing.length > 0) status = ["priority-high", "Please check"];
  else if (changes) status = ["pill-ok", "Up to date"];

  const saveSchedule = (schedule) => run(() => saveSyncSchedule(schedule), () => {});

  return (
    <div className="sync-page">
    <section className="sync-card" aria-label="SOP sync">
      <div className="sync-head">
        <div>
          <div className="sync-title">
            <h2>Synchronise SOPs to Oracle</h2>
            {status && <span className={`pill ${status[0]}`}>{status[1]}</span>}
          </div>
          <p className="muted">
            Saves new and changed files from the folders below in the Oracle database, where the app reads the SOPs.{" "}
            {nextRun ? "Press the button, or wait for the next scheduled run." : "Nothing changes until you press the button."}
          </p>
        </div>
        <div className="sync-actions">
          <button type="button" className="btn btn-ghost" onClick={check} disabled={busy || checking}>
            {checking && !busy ? "Checking…" : "Check again"}
          </button>
          {state?.available && (
            <button type="button" className="btn btn-primary" onClick={start} disabled={busy || checking || !(savingNow || removing)}>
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
      {!state && !error && <p className="muted">Comparing the folders with Oracle…</p>}
      {busy && (
        <div className="sync-busy" role="status">
          <progress aria-label="Synchronising" />
          <span className="muted">You can keep using the app.</span>
        </div>
      )}

      {changes && !busy && absent.length > 0 && (
        <p className="callout callout-warning">
          Not reached: {absent.map((f) => f.path).join(", ")}. The other folders can be synchronised. Nothing can be removed until{" "}
          {absent.length === 1 ? "this folder is" : "these folders are"} back or disabled.
        </p>
      )}
      {changes && !busy && (
        <>
          <dl className="sync-tiles">
            <Tile label="Same in both places" value={changes.unchanged} tone="ok" />
            <Tile label="New" value={changes.new.length} tone="todo" />
            <Tile label="Changed or moved" value={changes.changed.length + changes.moved.length} tone="todo" />
            <Tile label="No longer in the folders" value={missing.length} tone="todo" />
            <Tile label="Skipped" value={changes.unreadable.length} />
          </dl>

          {some && toSave > savingNow && (
            <p className="callout callout-warning">
              Only the ticked folders are saved: {savingNow} of {toSave} files. Tick more under Folders to save the rest.
            </p>
          )}
          {toSave === 0 && missing.length === 0 && (
            <p className="callout callout-ok">
              <strong>Oracle is up to date.</strong> There is nothing to save.
            </p>
          )}

          {toSave + missing.length + changes.unreadable.length > 0 && (
            <>
              <p className="kicker">Files to look at</p>
              <ul className="sync-list">
                {["new", "changed", "moved", "missing"].flatMap((kind) =>
                  changes[kind].map((f) => (
                    <FileRow key={f.id} kind={KINDS[kind]} name={f.file_name} note={kind === "missing" ? "Still in Oracle" : folderNote(f)} />
                  )),
                )}
                {changes.unreadable.map((path) => (
                  <FileRow key={path} kind={KINDS.unreadable} name={path.split(/[\\/]/).pop()} note="Empty, or could not be read" />
                ))}
              </ul>
            </>
          )}
          {missing.length > 0 && (
            <label className="sync-remove">
              <input type="checkbox" checked={removeMissing} onChange={(e) => setRemoveMissing(e.target.checked)} />
              Also remove the {missing.length === 1 ? "SOP that is" : `${missing.length} SOPs that are`} no longer in the folders
              from Oracle
            </label>
          )}
        </>
      )}

      {last?.state === "ready" && !busy && (
        <p className="sync-last muted small" role="status">
          Last synchronised{last.finished_at ? ` ${new Date(last.finished_at).toLocaleString()}` : ""}: {last.stored} saved,{" "}
          {last.removed} removed, {last.unchanged} unchanged.
        </p>
      )}
    </section>
    {state?.folders && <SopFolders folders={state.folders} history={state.folder_history ?? []} disabled={busy || checking}
      ticked={ticked.map((f) => f.id)} onTick={(ids, on) =>
        setUnticked((old) => [...old.filter((id) => !ids.includes(id)), ...(on ? [] : ids)])} onChanged={check} />}
    {state?.schedule && (
      <SyncSchedule key={JSON.stringify(state.schedule)} what="SOPs" schedule={state.schedule} nextRun={nextRun} onSave={saveSchedule} />
    )}
    {state?.history && <SyncHistory runs={state.history} />}
    </div>
  );
}
