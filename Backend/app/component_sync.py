"""Synchronising the reusable components to the Oracle tables from the app: the "Component sync" tab.

The components are read directly from PMS_LIVE, where they are kept; component_import.py does the copying.
The schedule and the history are kept by sop_schedule.py, as for the SOPs.
"""

import logging
import threading
from datetime import datetime, timezone

from . import component_import, component_library, embeddings, sop_db, sop_schedule

log = logging.getLogger(__name__)

SHOWN = 200  # files listed for each kind of change; the counts are always complete

_busy = threading.Lock()  # held during a run
_last: dict | None = None
_copier: component_import.Copier | None = None


class Unavailable(Exception):
    """The components can't be synchronised; the message is shown to the user."""


def _check_enabled() -> None:
    if not component_library.enabled():
        raise Unavailable("The components are not read from Oracle, so there is nothing to synchronise. "
                          "Set COMPONENTS_SOURCE=oracle in Backend/.env to use this.")


def _compare() -> tuple[dict, dict, dict, int]:
    """(new files, changed files, files that only our tables have), by key, and how many files are the same."""
    files = component_import.read_source()
    if not files:  # an empty source must not look as if every component was deleted
        raise Unavailable("No components were found in PMS_LIVE.")
    new, changed, gone = component_import.compare(files, component_import.stored_files())
    return new, changed, gone, len(files) - len(new) - len(changed)


def _listed(files: dict, limit: int | None = SHOWN) -> list[dict]:
    rows = [{"id": key, "file_name": f["file_name"], "component": f["comp_name"]} for key, f in files.items()]
    return sorted(rows, key=lambda r: (r["component"].casefold(), r["file_name"].casefold()))[:limit]


def _changes() -> dict:
    new, changed, gone, unchanged = _compare()
    return {"new": _listed(new), "changed": _listed(changed),
            "missing": _listed(gone, None),  # complete: these are what the user agrees to remove
            "counts": {"new": len(new), "changed": len(changed), "missing": len(gone), "unchanged": unchanged},
            "bytes": sum(item["blob_bytes"] for item in [*new.values(), *changed.values()])}


def status() -> dict:
    """The state of the synchronisation and, when none is running, what the next one would do. Blocking."""
    out = {"available": True, "reason": None, "running": False, "progress": None, "last": _last, "changes": None,
           "source": None, **sop_schedule.overview(sop_schedule.COMPONENTS)}
    if _busy.locked():
        copier = _copier
        return {**out, "running": True, "progress": copier and {"done": copier.done, "total": copier.total}}
    try:
        _check_enabled()
        out["source"] = component_import.source_name()
        return {**out, "changes": _changes()}
    except (Unavailable, sop_db.DatabaseError) as exc:
        return {**out, "available": False, "reason": str(exc)}
    except Exception:
        log.exception("The components could not be compared")
        return {**out, "available": False, "reason": "The components could not be compared; see the backend's log."}


def start(remove: list[str] | None = None, trigger: str = "manual") -> bool:
    """Save new and changed components in our tables, in the background. Files that PMS_LIVE no longer has are
    removed only if their id is in `remove`. False if a run is busy."""
    _check_enabled()
    if not _busy.acquire(blocking=False):
        return False
    threading.Thread(target=_run, args=(set(remove or []), trigger), name="component-sync", daemon=True).start()
    return True


def _run(remove: set[str], trigger: str) -> None:
    """The caller has taken _busy."""
    global _last, _copier

    def now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def started(copier: component_import.Copier) -> None:
        global _copier
        _copier = copier

    started_at = now()
    result = {"state": "failed", "reason": "The synchronisation failed; see the backend's log."}
    try:
        new, changed, missing, unchanged = _compare()
        todo = {**new, **changed}
        saved, problems = set(), {}
        if todo:
            copier = component_import.copy_files(todo, started)
            saved, problems = set(copier.saved), copier.problems
        gone = {key: missing[key] for key in missing if key in remove}
        component_import.remove_files(list(gone))
        names = sop_schedule.MAX_NAMES
        result = {"state": "ready", "stored": len(saved), "removed": len(gone),
                  "unchanged": unchanged,
                  "saved_files": sorted(todo[key]["file_name"] for key in saved)[:names],
                  "removed_files": sorted(row["file_name"] for row in gone.values())[:names]}
        if failed := len(todo) - len(saved):
            shown = [f"{todo[key]['file_name']}: {why}" for key, why in list(problems.items())[:5]]
            result |= {"state": "failed", "reason": f"{failed} of {len(todo)} files were not saved. "
                                                    + (component_import.NO_SPACE + " " if copier.no_space else "")
                                                    + "; ".join(shown)}
    except (Unavailable, sop_db.DatabaseError, embeddings.Unavailable) as exc:
        log.warning("The components were not synchronised: %s", exc)
        result["reason"] = str(exc)
    except Exception:
        log.exception("The components were not synchronised")
    finally:
        run = {"started_at": started_at, "finished_at": now(), "trigger": trigger, **result}
        sop_schedule.record(run, sop_schedule.COMPONENTS)
        _last, _copier = run, None
        _busy.release()


def reset_for_tests() -> None:
    global _last, _copier
    _last = _copier = None
