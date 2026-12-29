import { useState } from "react";
import { addSopFolder, removeSopFolder, switchSopFolder } from "./api.js";

function pill(folder) {
  if (!folder.active) return ["", "Disabled"];
  return folder.found ? ["pill-ok", "Enabled"] : ["priority-high", "Not found"];
}

const ACTIONS = { ADDED: "Added", ENABLED: "Enabled", DISABLED: "Disabled", REMOVED: "Removed" };

function FolderHistory({ history }) {
  return (
    <div className="sync-folder-history">
      <h3>Folder changes</h3>
      {history.length === 0 ? (
        <p className="muted sync-hint">No changes yet.</p>
      ) : (
        <div className="table-wrap sync-history">
          <table aria-label="Folder changes">
            <thead>
              <tr>
                <th>Date</th>
                <th>Action</th>
                <th>Folder</th>
              </tr>
            </thead>
            <tbody>
              {history.map((change, i) => (
                <tr key={`${change.changed_at}-${i}`}>
                  <td className="nowrap">
                    {new Date(change.changed_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}
                  </td>
                  <td>{ACTIONS[change.action] ?? change.action}</td>
                  <td className="sync-folder-path">{change.path}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// The folders the SOPs are read from. folders and history: see getSopSync.
// ticked: ids of the folders to synchronise this time. onTick(ids, on) changes that.
// onChanged loads the state again; it returns a promise.
export default function SopFolders({ folders, history, ticked, onTick, disabled, onChanged }) {
  const [path, setPath] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const locked = disabled || busy;
  const usable = folders.filter((f) => f.active && f.found).map((f) => f.id);

  const change = async (action) => {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(e.message);
    }
    await onChanged(); // also after an error: the list may have been changed by someone else
    setBusy(false);
  };

  const submit = (e) => {
    e.preventDefault();
    change(async () => {
      await addSopFolder(path);
      setPath("");
    });
  };

  return (
    <section className="sync-card" aria-label="Folders">
      <div className="sync-title">
        <h2>Folders</h2>
      </div>
      <p className="muted sync-hint">
        Tick the folders that <strong>Synchronise now</strong> should save from; subfolders are included. The schedule always
        uses every enabled folder. Disabling a folder or removing it from
        this list leaves its SOPs in Oracle until you choose to remove them above.
      </p>
      {usable.length > 1 && (
        <label className="sync-remove">
          <input
            type="checkbox"
            checked={ticked.length === usable.length}
            disabled={locked}
            onChange={(e) => onTick(usable, e.target.checked)}
          />
          All folders ({ticked.length} of {usable.length} ticked)
        </label>
      )}
      {folders.length > 0 && (
        <ul className="sync-list">
          {folders.map((folder) => {
            const [colour, label] = pill(folder);
            return (
              <li key={folder.id}>
                <input
                  type="checkbox"
                  className="sync-tick"
                  aria-label={`Synchronise ${folder.path}`}
                  checked={ticked.includes(folder.id)}
                  disabled={locked || !usable.includes(folder.id)}
                  onChange={(e) => onTick([folder.id], e.target.checked)}
                />
                <span className="sync-file">
                  <strong>{folder.path}</strong>
                  {folder.id === 0 && <span className="muted small">From SOP_DIR in Backend/.env</span>}
                  {folder.active && !folder.found && (
                    <span className="muted small">Check that the drive or share is connected, or disable this folder.</span>
                  )}
                </span>
                <span className="sync-folder-actions">
                  <span className={`pill ${colour}`}>{label}</span>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={locked}
                    aria-label={`${folder.active ? "Disable" : "Enable"} ${folder.path}`}
                    onClick={() => change(() => switchSopFolder(folder.id, !folder.active))}
                  >
                    {folder.active ? "Disable" : "Enable"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={locked}
                    aria-label={`Remove ${folder.path}`}
                    onClick={() => change(() => removeSopFolder(folder.id))}
                  >
                    Remove
                  </button>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {error && (
        <p className="callout callout-danger" role="alert">
          {error}
        </p>
      )}
      <form className="sync-fields" aria-label="Add a folder" onSubmit={submit}>
        <label className="sync-path">
          <span className="label">Folder path</span>
          <input
            type="text"
            required
            value={path}
            placeholder="D:\SOP or \\server\share\SOP"
            onChange={(e) => setPath(e.target.value)}
          />
        </label>
        <button type="submit" className="btn btn-primary" disabled={locked || !path.trim()}>
          Add folder
        </button>
      </form>
      <p className="muted small sync-hint">The path is on the computer that runs the app, not on the one you are using now.</p>
      <FolderHistory history={history} />
    </section>
  );
}
