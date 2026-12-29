import { useState } from "react";

const FREQUENCIES = [
  ["off", "Off (only by hand)"],
  ["hourly", "Every hour"],
  ["daily", "Every day"],
  ["weekly", "Every week"],
];
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]; // 0 = Monday, as on the backend

const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

// When to synchronise without anyone pressing the button. what: "SOPs" or "components". onSave(schedule) returns a promise.
export function SyncSchedule({ what, schedule, nextRun, onSave }) {
  const [draft, setDraft] = useState(schedule);
  const [saving, setSaving] = useState(false);
  const set = (change) => setDraft((d) => ({ ...d, ...change }));
  const changed = JSON.stringify(draft) !== JSON.stringify(schedule);
  const timed = draft.frequency === "daily" || draft.frequency === "weekly";

  const submit = async (e) => {
    e.preventDefault();
    setSaving(true);
    await onSave(draft);
    setSaving(false);
  };

  return (
    <form className="sync-card" aria-label="Schedule" onSubmit={submit}>
      <div className="sync-title">
        <h2>Schedule</h2>
        <span className={`pill ${nextRun ? "pill-ok" : ""}`}>{nextRun ? `Next run: ${when(nextRun)}` : "Off"}</span>
      </div>
      <p className="muted sync-hint">
        Saves new and changed {what} without anyone pressing the button. A scheduled run never removes {what}. The app must be
        running; a missed run is done when it starts again.
      </p>
      <div className="sync-fields">
        <label>
          <span className="label">Repeat</span>
          <select value={draft.frequency} onChange={(e) => set({ frequency: e.target.value })}>
            {FREQUENCIES.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {draft.frequency === "weekly" && (
          <label>
            <span className="label">Day</span>
            <select value={draft.weekday} onChange={(e) => set({ weekday: Number(e.target.value) })}>
              {DAYS.map((day, i) => (
                <option key={day} value={i}>
                  {day}
                </option>
              ))}
            </select>
          </label>
        )}
        {timed && (
          <label>
            <span className="label">Time (server)</span>
            <input type="time" required value={draft.time} onChange={(e) => set({ time: e.target.value })} />
          </label>
        )}
        <button type="submit" className="btn btn-primary" disabled={saving || !changed}>
          {saving ? "Saving…" : "Save schedule"}
        </button>
      </div>
    </form>
  );
}

function Files({ label, names }) {
  if (!names?.length) return null;
  return (
    <div className="muted small">
      {label}: {names.join(", ")}
    </div>
  );
}

// Every synchronisation, newest first.
export function SyncHistory({ runs }) {
  return (
    <section className="sync-card" aria-label="History">
      <div className="sync-title">
        <h2>History</h2>
      </div>
      {runs.length === 0 ? (
        <p className="muted sync-hint">No synchronisations yet.</p>
      ) : (
        <div className="table-wrap sync-history">
          <table>
            <thead>
              <tr>
                <th>Date</th>
                <th>Started</th>
                <th>Result</th>
                <th className="num">Saved</th>
                <th className="num">Removed</th>
                <th className="num">Unchanged</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run, i) => (
                <tr key={`${run.started_at}-${i}`}>
                  <td className="nowrap">{when(run.started_at)}</td>
                  <td>{run.trigger === "schedule" ? "By schedule" : "By hand"}</td>
                  <td>
                    <span className={`pill ${run.state === "ready" ? "pill-ok" : "pill-danger"}`}>
                      {run.state === "ready" ? "Done" : "Failed"}
                    </span>
                    {run.reason && <div className="small">{run.reason}</div>}
                    <Files label="Only from" names={run.folders} />
                    <Files label="Saved" names={run.saved_files} />
                    <Files label="Removed" names={run.removed_files} />
                  </td>
                  <td className="num">{run.stored ?? "–"}</td>
                  <td className="num">{run.removed ?? "–"}</td>
                  <td className="num">{run.unchanged ?? "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
