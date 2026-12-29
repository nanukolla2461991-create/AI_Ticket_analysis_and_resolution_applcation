"""The schedule and history of the SOP synchronisation, with the fake tables of test_sop_from_oracle."""
import json
from datetime import datetime, timedelta

import pytest

from app import auth, sop_db, sop_schedule, sops
from test_sop_from_oracle import finish, folder, ids, sync, tables  # noqa: F401
from test_sops import make_docx

MONDAY = datetime(2026, 12, 28, 14, 30)


def plan(frequency, time="02:00", weekday=0):
    return {"frequency": frequency, "time": time, "weekday": weekday}


@pytest.mark.parametrize("schedule, expected", [
    (plan("off"), None),
    (plan("hourly"), datetime(2026, 12, 28, 15, 0)),
    (plan("daily", "14:31"), datetime(2026, 12, 28, 14, 31)),
    (plan("daily", "14:30"), datetime(2026, 12, 29, 14, 30)),  # exactly now is not again now
    (plan("weekly", "02:00", 0), datetime(2027, 1, 4, 2, 0)),
    (plan("weekly", "18:00", 0), datetime(2026, 12, 28, 18, 0)),
    (plan("weekly", "02:00", 6), datetime(2027, 1, 3, 2, 0)),
])
def test_next_run(schedule, expected):
    assert sop_schedule.next_run(schedule, MONDAY) == expected


def make_due():
    data = sop_schedule._load()
    sop_schedule._save({**data, "next_run": (datetime.now() - timedelta(hours=3)).isoformat()})


def test_set_and_read_the_schedule(client, tables):  # noqa: F811
    assert client.get("/api/sops/sync").json()["schedule"]["frequency"] == "off"
    r = client.put("/api/sops/sync/schedule", json=plan("weekly", "07:15", 4))
    assert r.status_code == 200 and r.json()["schedule"] == plan("weekly", "07:15", 4)
    planned = datetime.fromisoformat(client.get("/api/sops/sync").json()["next_run"])
    assert planned.tzinfo and (planned.weekday(), planned.hour, planned.minute) == (4, 7, 15)
    client.put("/api/sops/sync/schedule", json=plan("off"))
    assert client.get("/api/sops/sync").json()["next_run"] is None


@pytest.mark.parametrize("bad", [plan("yearly"), plan("daily", "25:00"), plan("daily", "7:5"), plan("weekly", weekday=7)])
def test_bad_schedules_are_refused(client, tables, bad):  # noqa: F811
    assert client.put("/api/sops/sync/schedule", json=bad).status_code == 422


def test_only_admin_can_set_it(client, tables, monkeypatch):  # noqa: F811
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert client.put("/api/sops/sync/schedule", json=plan("daily")).status_code == 401
    user = {"Authorization": f"Bearer {auth.issue_token('user')}"}
    assert client.put("/api/sops/sync/schedule", json=plan("daily"), headers=user).status_code == 403


def test_a_due_run_adds_and_updates_but_never_removes(client, folder, tables):  # noqa: F811
    path, _ = folder
    make_docx(path / "Green.docx", ["Green screen."])
    (path / "Blue.docx").unlink()
    client.put("/api/sops/sync/schedule", json=plan("daily"))
    assert not sop_schedule.tick()  # not due yet
    make_due()
    assert sop_schedule.tick()
    finish()
    assert set(ids(client)) == {"Red", "Green", "Blue"}
    body = client.get("/api/sops/sync").json()
    run = body["history"][0]
    assert (run["trigger"], run["state"], run["stored"], run["removed"]) == ("schedule", "ready", 1, 0)
    assert run["saved_files"] == ["Green.docx"] and run["started_at"] <= run["finished_at"]
    assert datetime.fromisoformat(body["next_run"]) > datetime.now().astimezone()
    assert not sop_schedule.tick()  # once, not again and again


def test_manual_runs_are_in_the_history_with_what_they_removed(client, folder, tables):  # noqa: F811
    path, _ = folder
    (path / "Blue.docx").unlink()
    sync(client, ids(client)["Blue"])
    run = client.get("/api/sops/sync").json()["history"][0]
    assert run["trigger"] == "manual" and run["removed_files"] == ["Blue.docx"] and run["saved_files"] == []


def test_failures_are_in_the_history(client, tables, monkeypatch):  # noqa: F811
    client.put("/api/sops/sync/schedule", json=plan("hourly"))
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    make_due()
    assert sop_schedule.tick()
    finish()
    tables.error = None
    monkeypatch.setenv("SOP_DIR", "")
    make_due()
    assert not sop_schedule.tick()
    body = client.get("/api/sops/sync").json()
    assert [r["state"] for r in body["history"][:2]] == ["failed", "failed"] and not body["available"]
    assert "no SOP folder" in body["history"][0]["reason"] and "ORA-12541" in body["history"][1]["reason"]
    assert datetime.fromisoformat(body["next_run"]) > datetime.now().astimezone()  # it doesn't fail every 20 seconds


def test_waits_while_another_run_is_busy(client, tables, monkeypatch):  # noqa: F811
    client.put("/api/sops/sync/schedule", json=plan("daily"))
    make_due()
    monkeypatch.setattr(sops, "_database", {"state": "running"})
    assert not sop_schedule.tick()
    monkeypatch.setattr(sops, "_database", None)
    assert sop_schedule.tick()
    finish()


def test_history_is_limited_and_a_damaged_file_is_set_aside():
    for i in range(sop_schedule.MAX_HISTORY + 5):
        sop_schedule.record({"n": i})
    history = json.loads(sop_schedule._file().read_text(encoding="utf-8"))["history"]
    assert len(history) == sop_schedule.MAX_HISTORY and history[0]["n"] == sop_schedule.MAX_HISTORY + 4
    sop_schedule._file().write_text("{half", encoding="utf-8")
    assert sop_schedule.overview() == {"schedule": sop_schedule.OFF, "next_run": None, "history": []}
    assert sop_schedule._file().with_suffix(".damaged").exists()
