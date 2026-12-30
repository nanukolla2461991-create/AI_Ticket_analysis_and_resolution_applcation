import { useEffect, useState } from "react";
import { AuthRequiredError, testBackend, testDatabase } from "./api.js";

const LABELS = { idle: "Not tested", testing: "Testing…", ok: "Connected", failed: "Not connected" };
const IDLE = { status: "idle", message: "" };

function TestButton({ name, state, onTest, disabled }) {
  return (
    <button
      type="button"
      className="theme-toggle connection-test"
      onClick={onTest}
      disabled={disabled || state.status === "testing"}
      title={disabled ? `Sign in to test the ${name.toLowerCase()} connection` : `Test the ${name.toLowerCase()} connection`}
    >
      <span className={`connection-dot connection-${state.status}`} aria-hidden="true" />
      {name}: {LABELS[state.status]}
    </button>
  );
}

// Two buttons for the top bar. The backend is tested when the page opens. The database is tested only on
// request: repeated automatic sign-ins with a wrong password could lock the Oracle account.
export default function ConnectionTests({ needsSignIn, onAuthRequired }) {
  const [backend, setBackend] = useState(IDLE);
  const [database, setDatabase] = useState(IDLE);

  const run = async (test, setState) => {
    setState({ status: "testing", message: "" });
    try {
      await test();
      setState({ status: "ok", message: "" });
    } catch (e) {
      if (e instanceof AuthRequiredError) {
        setState(IDLE);
        onAuthRequired();
      } else {
        setState({ status: "failed", message: e.message });
      }
    }
  };

  useEffect(() => {
    run(testBackend, setBackend);
  }, []);

  return (
    <>
      <TestButton name="Backend" state={backend} onTest={() => run(testBackend, setBackend)} />
      <TestButton name="Database" state={database} onTest={() => run(testDatabase, setDatabase)} disabled={needsSignIn} />
      <div className="connection-messages" role="status">
        {backend.message && <p>Backend: {backend.message}</p>}
        {database.message && <p>Database: {database.message}</p>}
      </div>
    </>
  );
}
