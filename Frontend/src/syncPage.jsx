import { useCallback, useEffect, useRef, useState } from "react";
import { AuthRequiredError } from "./api.js";

// What the SOP sync and the Component sync pages have in common.

const POLL_DELAY = 1500; // ms between checks while a synchronisation is running
const MAX_DELAY = 2 ** 31 - 1; // the longest wait a browser can time
const START_DELAY = 25000; // ms after a planned time by which the backend has started the run

// Keeps the state from `load` (a function that never changes) up to date, also during a run and after a scheduled one.
export function useSync(load, onAuthRequired) {
  const [state, setState] = useState(null);
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const mounted = useRef(true);

  // Does something, then loads the new state.
  const run = useCallback(async (action, setBusy) => {
    setBusy(true);
    setError("");
    try {
      await action();
      const next = await load();
      if (mounted.current) setState(next);
    } catch (e) {
      if (!mounted.current) return;
      if (e instanceof AuthRequiredError) onAuthRequired();
      setError(e.message);
    } finally {
      if (mounted.current) setBusy(false);
    }
    // onAuthRequired is a new function on every render of the page; it always does the same.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const check = useCallback(() => run(async () => {}, setChecking), [run]);

  useEffect(() => {
    mounted.current = true;
    check();
    return () => {
      mounted.current = false;
    };
  }, [check]);

  const running = !!state?.running;
  useEffect(() => {
    if (!running || checking || error) return undefined;
    const timer = setTimeout(check, POLL_DELAY);
    return () => clearTimeout(timer);
  }, [running, checking, error, check]);

  // Show a scheduled run while this tab is open.
  const nextRun = state?.next_run;
  useEffect(() => {
    if (!nextRun) return undefined;
    const timer = setTimeout(check, Math.min(Math.max(new Date(nextRun) - Date.now(), 0) + START_DELAY, MAX_DELAY));
    return () => clearTimeout(timer);
  }, [nextRun, check]);

  return { state, error, checking, run, check };
}

export function FileRow({ kind, name, note }) {
  return (
    <li>
      <span className="sync-file">
        <strong>{name}</strong>
        {note && <span className="muted small">{note}</span>}
      </span>
      <span className={`pill ${kind.pill}`}>{kind.label}</span>
    </li>
  );
}

export function Tile({ label, value, tone }) {
  return (
    <div className={`sync-tile ${value > 0 && tone ? `tone-${tone}` : ""}`}>
      <dt>{label}</dt>
      <dd>{value.toLocaleString()}</dd>
    </div>
  );
}
