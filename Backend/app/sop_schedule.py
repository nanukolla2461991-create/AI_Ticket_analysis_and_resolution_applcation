"""When the SOPs and the components are synchronised to Oracle by themselves, and the history of all synchronisations.

Each kind has one small file, Backend/data/sop_sync.json (or the file in SOP_SYNC_FILE) and component_sync.json (or
COMPONENT_SYNC_FILE), not in Oracle, so that a run that failed because the database was down is in the history too.

A scheduled run saves what is new and changed and never removes anything. Times are the server's local time. A run that was
missed because the app was not running is done once when it starts again.
"""

import json
import logging
import os
import threading
from datetime import datetime, time, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parents[1] / "data"
SOPS, COMPONENTS = "sops", "components"
FILES = {SOPS: ("SOP_SYNC_FILE", DATA / "sop_sync.json"),
         COMPONENTS: ("COMPONENT_SYNC_FILE", DATA / "component_sync.json")}
OFF = {"frequency": "off", "time": "02:00", "weekday": 0}
MAX_HISTORY = 200
SHOWN_HISTORY = 50
MAX_NAMES = 50          # file names kept for one run
CHECK_SECONDS = 20

_lock = threading.Lock()
_stop = threading.Event()


def _file(kind: str = SOPS) -> Path:
    setting, default = FILES[kind]
    configured = os.getenv(setting, "").strip().strip('"')
    return Path(configured) if configured else default


def _load(kind: str = SOPS) -> dict:
    empty = {"schedule": dict(OFF), "next_run": None, "history": []}
    path = _file(kind)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {**empty, **data} if isinstance(data, dict) else empty
    except FileNotFoundError:
        return empty
    except ValueError:  # keep the damaged file for a look, and start again
        log.warning("%s is damaged; it was renamed and the schedule is off", path.name)
        os.replace(path, path.with_suffix(".damaged"))
        return empty


def _save(data: dict, kind: str = SOPS) -> None:
    path = _file(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)  # never a half-written file


def next_run(schedule: dict, after: datetime) -> datetime | None:
    """The first planned time after `after`. Both are local times without a time zone."""
    if schedule["frequency"] == "off":
        return None
    if schedule["frequency"] == "hourly":
        return after.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    planned = datetime.combine(after.date(), time.fromisoformat(schedule["time"]))
    step = 1
    if schedule["frequency"] == "weekly":
        planned += timedelta(days=(schedule["weekday"] - after.weekday()) % 7)
        step = 7
    return planned if planned > after else planned + timedelta(days=step)


def _iso(moment: datetime | None) -> str | None:
    return moment and moment.isoformat(timespec="seconds")


def overview(kind: str = SOPS) -> dict:
    """The schedule, the next run (with its time zone) and the latest runs, newest first."""
    with _lock:
        data = _load(kind)
    planned = data["next_run"] and datetime.fromisoformat(data["next_run"]).astimezone()
    return {"schedule": data["schedule"], "next_run": _iso(planned), "history": data["history"][:SHOWN_HISTORY]}


def set_schedule(schedule: dict, kind: str = SOPS) -> None:
    with _lock:
        data = _load(kind)
        _save({**data, "schedule": schedule, "next_run": _iso(next_run(schedule, datetime.now()))}, kind)


def record(run: dict, kind: str = SOPS) -> None:
    """Add a run to the history. A problem with the file must not make the synchronisation itself fail."""
    try:
        with _lock:
            data = _load(kind)
            _save({**data, "history": [run, *data["history"]][:MAX_HISTORY]}, kind)
    except OSError:
        log.exception("The synchronisation was not added to the history")


def _starter(kind: str):
    """The function that starts a run, and the exception with the reason why it can't."""
    from . import component_sync, sops

    if kind == COMPONENTS:
        return component_sync.start, component_sync.Unavailable
    return sops.start_sync, sops.SopsUnavailable


def tick(now: datetime | None = None, kind: str = SOPS) -> bool:
    """Start the planned run if it is due. True if it was started."""
    start_run, unavailable = _starter(kind)
    now = now or datetime.now()
    with _lock:
        data = _load(kind)
    if not data["next_run"] or datetime.fromisoformat(data["next_run"]) > now:
        return False
    started = False
    try:
        started = start_run(trigger="schedule")
        if not started:  # another run is busy: try again at the next check
            return False
    except unavailable as exc:
        moment = datetime.now().astimezone().isoformat(timespec="seconds")
        record({"started_at": moment, "finished_at": moment, "trigger": "schedule", "state": "failed",
                "reason": str(exc)}, kind)
    with _lock:
        latest = _load(kind)  # it may have been changed in the meantime
        if latest["next_run"] == data["next_run"]:
            _save({**latest, "next_run": _iso(next_run(latest["schedule"], now))}, kind)
    return started


def _watch() -> None:
    while not _stop.wait(CHECK_SECONDS):
        for kind in FILES:
            try:
                tick(kind=kind)
            except Exception:  # the next check may work
                log.exception("The scheduled synchronisation of the %s could not be started", kind)


def start() -> None:
    _stop.clear()
    threading.Thread(target=_watch, name="sop-schedule", daemon=True).start()


def stop() -> None:
    _stop.set()
