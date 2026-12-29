"""The synchronisation of the components, with fakes for PMS_LIVE, the tables and the copying."""
import io
import time
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app import auth, component_import, component_sync, component_text, embeddings, sop_db, sop_schedule


def item(number, name="a.sql", **more):
    return {**dict.fromkeys(component_import.COLUMNS), "rowid": f"r{number}", "detail_id": number, "component_id": number,
            "file_name": name, "comp_name": f"Component {number}", "blob_bytes": 100, **more}


@pytest.fixture
def source(monkeypatch):
    """Stands in for PMS_LIVE."""
    files = {"component-1": item(1, "one.sql"), "component-2": item(2, "two.sql")}
    monkeypatch.setenv("COMPONENTS_SOURCE", "oracle")
    for name, value in (("USER", "u"), ("PASSWORD", "p"), ("DSN", "d"), ("TABLE", "PMS_LIVE.FILES"), ("HEADER_TABLE", "PMS_LIVE.C")):
        monkeypatch.setenv(f"PMS_{name}", value)
    monkeypatch.setattr(component_import, "read_source", lambda: dict(files))
    return files


@pytest.fixture
def tables(monkeypatch):
    """Stands in for our tables: `rows` is what is stored, `broken` the files that fail, `error` a database problem."""
    fake = SimpleNamespace(rows={}, broken={}, error=None, copied=[])

    def stored_files():
        if fake.error:
            raise fake.error
        return dict(fake.rows)

    def copy_files(files, started=None):
        copier = SimpleNamespace(saved=[], problems={}, no_space=False, done=0, total=len(files))
        started(copier)
        for key, new in files.items():
            fake.copied.append(key)
            if key in fake.broken:
                copier.problems[key] = fake.broken[key]
            else:
                fake.rows[key] = {c: new[c] for c in component_import.COLUMNS}
                copier.saved.append(key)
        return copier

    monkeypatch.setattr(component_import, "stored_files", stored_files)
    monkeypatch.setattr(component_import, "copy_files", copy_files)
    monkeypatch.setattr(component_import, "remove_files", lambda keys: [fake.rows.pop(k) for k in keys])
    return fake


def finish():
    end = time.time() + 10
    while component_sync._busy.locked():
        assert time.time() < end
        time.sleep(0.01)


def sync(client, *remove):
    assert client.post("/api/components/sync", json={"remove": list(remove)}).status_code == 202
    finish()
    return client.get("/api/components/sync").json()


def test_lists_then_saves_new_and_changed_files(client, source, tables):
    body = client.get("/api/components/sync").json()
    assert body["available"] and body["source"] == "PMS_LIVE" and body["changes"]["bytes"] == 200
    assert [f["file_name"] for f in body["changes"]["new"]] == ["one.sql", "two.sql"]
    assert tables.copied == []  # looking changes nothing
    body = sync(client)
    assert body["changes"]["counts"] == {"new": 0, "changed": 0, "missing": 0, "unchanged": 2}
    assert (body["last"]["state"], body["last"]["stored"]) == ("ready", 2)
    source["component-2"] = item(2, "two.sql", comp_status="APPROVED")
    assert [f["id"] for f in client.get("/api/components/sync").json()["changes"]["changed"]] == ["component-2"]
    body = sync(client)
    assert (body["last"]["stored"], body["last"]["unchanged"], body["last"]["saved_files"]) == (1, 1, ["two.sql"])
    assert tables.copied == ["component-1", "component-2", "component-2"]


def test_removes_only_what_was_chosen_and_is_gone(client, source, tables):
    sync(client)
    del source["component-1"]
    body = sync(client)
    assert set(tables.rows) == {"component-1", "component-2"} and body["changes"]["counts"]["missing"] == 1
    body = sync(client, "component-1", "component-2")  # 2 is still in PMS_LIVE, so it stays
    assert set(tables.rows) == {"component-2"} and body["last"]["removed_files"] == ["one.sql"]


def test_an_empty_source_never_offers_to_remove_everything(client, source, tables):
    sync(client)
    source.clear()
    body = client.get("/api/components/sync").json()
    assert not body["available"] and body["changes"] is None
    sync(client, "component-1", "component-2")
    assert len(tables.rows) == 2


def test_failed_files_are_named(client, source, tables):
    tables.broken = {"component-2": "ORA-03113"}
    run = sync(client)["history"][0]
    assert (run["state"], run["stored"]) == ("failed", 1)
    assert "1 of 2" in run["reason"] and "two.sql: ORA-03113" in run["reason"]


def test_problems_are_explained(client, source, tables, monkeypatch):
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    assert "ORA-12541" in client.get("/api/components/sync").json()["reason"]
    assert "ORA-12541" in sync(client)["history"][0]["reason"]
    monkeypatch.delenv("PMS_DSN")
    assert "PMS_DSN" in client.get("/api/components/sync").json()["reason"]
    monkeypatch.delenv("COMPONENTS_SOURCE")
    assert "COMPONENTS_SOURCE" in client.get("/api/components/sync").json()["reason"]
    assert client.post("/api/components/sync", json={}).status_code == 400


def test_one_run_at_a_time_with_progress(client, source, tables, monkeypatch):
    with component_sync._busy:
        monkeypatch.setattr(component_sync, "_copier", SimpleNamespace(done=3, total=9))
        body = client.get("/api/components/sync").json()
        assert body["running"] and body["progress"] == {"done": 3, "total": 9}
        assert client.post("/api/components/sync", json={}).status_code == 409


def test_the_schedule_is_separate_from_the_sops(client, source, tables):
    plan = {"frequency": "daily", "time": "03:00", "weekday": 0}
    assert client.put("/api/components/sync/schedule", json=plan).json()["schedule"] == plan
    assert client.get("/api/sops/sync").json()["schedule"]["frequency"] == "off"
    data = sop_schedule._load(sop_schedule.COMPONENTS)
    sop_schedule._save({**data, "next_run": (datetime.now() - timedelta(hours=1)).isoformat()}, sop_schedule.COMPONENTS)
    assert not sop_schedule.tick()  # nothing is due for the SOPs
    assert sop_schedule.tick(kind=sop_schedule.COMPONENTS)
    finish()
    body = client.get("/api/components/sync").json()
    assert body["history"][0]["trigger"] == "schedule" and body["history"][0]["stored"] == 2
    assert datetime.fromisoformat(body["next_run"]) > datetime.now().astimezone()
    assert client.get("/api/sops/sync").json()["history"] == []


def test_only_admin(client, source, tables, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "pw")
    user = {"Authorization": f"Bearer {auth.issue_token('user')}"}
    assert client.get("/api/components/sync", headers=user).status_code == 403
    assert client.post("/api/components/sync", json={}, headers=user).status_code == 403


class FakeSession:
    """A connection and its cursor in one."""
    call_timeout = 0
    rollback = commit = lambda self: None

    def __enter__(self):
        self.connection = self
        return self

    def __exit__(self, *_):
        return False


def test_copying_stops_when_the_database_is_full(source, monkeypatch):
    monkeypatch.setattr(component_import, "source_session", FakeSession)
    monkeypatch.setattr(sop_db, "_session", FakeSession)
    copier = component_import.Copier({f"k{i}": item(i, blob_bytes=i) for i in range(5)})

    def copy(key, *_):
        if key == "k1":
            raise RuntimeError("ORA-01653: unable to extend table")

    monkeypatch.setattr(copier, "copy", copy)
    copier.work()
    assert copier.saved == ["k0"] and copier.problems == {"k1": "ORA-01653"} and copier.no_space


def test_table_names_are_checked(source, monkeypatch):
    monkeypatch.setenv("PMS_TABLE", "x where 1=1; --")
    with pytest.raises(sop_db.DatabaseError, match="PMS_TABLE"):
        component_import.settings()


def test_text_of_files():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("a/run.sql", "select 1 from dual")
        z.writestr("logo.png", b"\x89PNG....")
    text, status = component_text.extract("x.zip", archive.getvalue())
    assert status == "zip" and "# file a/run.sql" in text and "select 1" in text and "# file logo.png" in text
    assert component_text.extract("a.sql", "caf\u00e9".encode("cp1252")) == ("caf\u00e9", "text")
    assert component_text.extract("old.doc", b"\x00\x01Hello world\x00\x02")[0] == "Hello world"
    assert component_text.extract("bad.pdf", b"\x00%broken file\x00")[1].startswith("error:")
    assert component_text.extract("a.sql", None) == ("", "empty")
    assert component_text.extract("a.sql", b"x" * (component_text.MAX_BYTES + 1)) == ("", "too_large")


@pytest.mark.skipif(not (embeddings.DEFAULT_DIR / "tokenizer.json").is_file(), reason="the model is not installed")
def test_text_pieces():
    pytest.importorskip("tokenizers")
    details = item(1, "one.sql", module="PO")
    assert component_text.pieces(details, " ") == ["Component: Component 1\nFile: one.sql\nModule: PO\nComponent ID: 1\nContent:"]
    parts = component_text.pieces(details, " ".join(f"word{i}" for i in range(400)))
    assert len(parts) > 2 and all(p.startswith("Component: Component 1\n") for p in parts)
    assert "word0 " in parts[0] and parts[-1].endswith("word399")
