"""Synchronising from more than one folder, with the fake tables of test_sop_from_oracle."""
import shutil

import pytest

from app import auth, sop_db, sops
from test_sop_from_oracle import finish, folder, ids, names, sync, tables  # noqa: F401
from test_sops import make_docx


@pytest.fixture
def second(tmp_path_factory):
    path = tmp_path_factory.mktemp("second") / "HR"
    (path / "Pay").mkdir(parents=True)
    make_docx(path / "Red.docx", ["Another red."])  # the same name as in the first folder
    make_docx(path / "Pay" / "Green.docx", ["Green screen."])
    return path


def add(client, path):
    return client.post("/api/sops/folders", json={"path": str(path)})


def state(client):
    return client.get("/api/sops/sync").json()


def folder_id(client, path):
    return next(f["id"] for f in state(client)["folders"] if f["path"] == str(path))


def test_all_folders_are_synchronised(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    before = set(tables.rows)
    assert add(client, f' "{second}" ').status_code == 201
    status = state(client)
    assert [(f["path"], f["active"], f["found"]) for f in status["folders"]] == [
        (str(first), True, True), (str(second), True, True)]  # SOP_DIR is written to the table as well
    assert all(f["id"] for f in status["folders"])
    changes = status["changes"]
    assert names(changes["new"]) == ["Green.docx", "Red.docx"] and changes["unchanged"] == 2
    assert changes["changed"] == changes["moved"] == changes["missing"] == []

    assert sync(client)["stored"] == 2
    assert before < set(tables.rows) and len(tables.rows) == 4  # what was stored kept its id
    assert state(client)["changes"]["unchanged"] == 4
    sops.reset_for_tests()
    shown = {(s["file_name"], s["folder"]) for s in client.get("/api/sops").json()["sops"]}
    assert ("Red.docx", "") in shown and ("Red.docx", "HR") in shown
    assert any(name == "Green.docx" and where.replace("\\", "/") == "HR/Pay" for name, where in shown)


def test_the_table_counts_and_not_sop_dir(client, folder, tables, second, monkeypatch):  # noqa: F811
    add(client, second)
    sync(client)
    monkeypatch.setenv("SOP_DIR", "")
    status = state(client)
    assert len(status["folders"]) == 2 and status["changes"]["unchanged"] == 4


def test_an_absent_folder_never_makes_sops_disappear(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    add(client, second)
    sync(client)
    everything = set(tables.rows)
    away = second.with_name("away")
    second.rename(away)
    shutil.copy(away / "Pay" / "Green.docx", first / "Green too.docx")  # must not be stored a second time
    make_docx(first / "Yellow.docx", ["Yellow screen."])

    status = state(client)
    assert status["available"] and [f["found"] for f in status["folders"]] == [True, False]
    assert names(status["changes"]["new"]) == ["Yellow.docx"]
    assert status["changes"]["missing"] == status["changes"]["moved"] == []
    result = sync(client, *everything)
    assert result["stored"] == 1 and result["removed"] == 0 and str(second) in result["reason"]
    assert everything < set(tables.rows) and len(tables.rows) == 5

    away.rename(second)
    changes = state(client)["changes"]
    assert changes["new"] == changes["changed"] == changes["missing"] == []


def test_switching_off_and_removing_leave_the_sops_until_confirmed(client, folder, tables, second):  # noqa: F811
    add(client, second)
    sync(client)
    address = f"/api/sops/folders/{folder_id(client, second)}"
    assert client.put(address, json={"active": False}).status_code == 200
    status = state(client)
    assert [(f["active"], f["found"]) for f in status["folders"]] == [(True, True), (False, None)]
    assert names(status["changes"]["missing"]) == ["Green.docx", "Red.docx"]
    sync(client)
    assert len(tables.rows) == 4

    client.put(address, json={"active": True})
    assert state(client)["changes"]["missing"] == []
    assert client.delete(address).status_code == 200
    missing = [m["id"] for m in state(client)["changes"]["missing"]]
    assert sync(client, *missing)["removed"] == 2 and set(ids(client)) == {"Red", "Blue"}
    assert client.delete(address).status_code == client.put(address, json={"active": True}).status_code == 404


def test_sop_dir_can_be_disabled_and_removed_too(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    assert client.put("/api/sops/folders/0", json={"active": False}).status_code == 200
    status = state(client)
    assert "disabled" in status["reason"] and [(f["path"], f["active"]) for f in status["folders"]] == [(str(first), False)]
    client.put(f"/api/sops/folders/{tables.folders[0].id}", json={"active": True})
    assert state(client)["changes"]["unchanged"] == 2  # still the main folder: the ids are the same
    assert client.delete(f"/api/sops/folders/{tables.folders[0].id}").status_code == 200
    status = state(client)
    assert status["folders"] == [] and "no SOP folder" in status["reason"]  # SOP_DIR does not come back by itself
    assert client.delete("/api/sops/folders/0").status_code == 404 and len(tables.rows) == 2
    add(client, second)
    assert [f["path"] for f in state(client)["folders"]] == [str(second)]
    add(client, first)
    assert state(client)["changes"]["unchanged"] == 2  # recognised again


def test_removing_sop_dir_before_any_other_change(client, folder, tables):  # noqa: F811
    assert client.delete("/api/sops/folders/0").status_code == 200
    assert state(client)["folders"] == [] and [c.action for c in tables.changes] == ["REMOVED", "ADDED"]


def test_every_change_is_in_the_history(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    add(client, second)
    address = f"/api/sops/folders/{folder_id(client, second)}"
    client.put(address, json={"active": False})
    client.put(address, json={"active": True})
    client.delete(address)
    add(client, second / "none")  # refused, so not a change
    history = state(client)["folder_history"]
    assert [(c["path"], c["action"]) for c in history] == [
        (str(second), "REMOVED"), (str(second), "ENABLED"), (str(second), "DISABLED"), (str(second), "ADDED"),
        (str(first), "ADDED")]
    assert all(c["changed_at"].endswith("+00:00") for c in history)


def start(client, folders, *remove):
    reply = client.post("/api/sops/sync", json={"remove": list(remove), "folders": folders})
    assert reply.status_code == 202, reply.text
    return finish()


def test_only_the_ticked_folders_are_saved(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    add(client, second)
    make_docx(first / "Yellow.docx", ["Yellow screen."])
    make_docx(first / "Red.docx", ["Red screen, second edition."])
    old_red = next(r["doc"].content_hash for r in tables.rows.values() if r["doc"].file_name == "Red.docx")
    main_id, second_id = folder_id(client, first), folder_id(client, second)
    assert {(c["file_name"], c["folder_id"]) for c in state(client)["changes"]["new"]} == {
        ("Yellow.docx", main_id), ("Green.docx", second_id), ("Red.docx", second_id)}

    result = start(client, [second_id])
    assert result["stored"] == 2 and result["removed"] == 0 and result["folders"] == [str(second)]
    assert old_red in {r["doc"].content_hash for r in tables.rows.values()}  # the changed file was left as it was
    changes = state(client)["changes"]
    assert names(changes["new"]) == ["Yellow.docx"] and names(changes["changed"]) == ["Red.docx"]
    assert changes["missing"] == []
    assert start(client, [main_id])["stored"] == 2 and state(client)["changes"]["unchanged"] == 5


def test_sops_of_unticked_folders_can_not_be_removed(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    add(client, second)
    sync(client)
    everything = list(tables.rows)
    make_docx(second / "Red.docx", ["Another red, changed."])
    assert start(client, [folder_id(client, first)], *everything)["removed"] == 0 and set(tables.rows) == set(everything)
    (second / "Red.docx").unlink()  # really gone: the box to remove it counts, whichever folder is ticked
    gone = state(client)["changes"]["missing"]
    assert names(gone) == ["Red.docx"]
    assert start(client, [folder_id(client, first)], gone[0]["id"])["removed"] == 1 and len(tables.rows) == 3


def test_a_file_moved_to_an_unticked_folder_waits(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    add(client, second)
    sync(client)
    (first / "Blue.docx").rename(second / "Blue.docx")
    start(client, [folder_id(client, first)])
    assert "Blue" in ids(client) and names(state(client)["changes"]["moved"]) == ["Blue.docx"]
    start(client, [folder_id(client, second)])
    assert "Blue" in ids(client) and len(tables.rows) == 4 and state(client)["changes"]["unchanged"] == 4


def test_a_ticked_folder_that_is_no_longer_there(client, folder, tables, second):  # noqa: F811
    add(client, second)
    number = folder_id(client, second)
    client.put(f"/api/sops/folders/{number}", json={"active": False})
    reply = client.post("/api/sops/sync", json={"folders": [number]})
    assert reply.status_code == 400 and "has changed" in reply.json()["detail"]


def test_a_copy_in_a_new_folder_does_not_replace_the_first(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    shutil.copy(first / "Blue.docx", second / "B.docx")  # a shorter name wins within one folder only
    add(client, second)
    changes = state(client)["changes"]
    assert names(changes["new"]) == ["Green.docx", "Red.docx"] and changes["moved"] == changes["missing"] == []


def test_an_unreadable_file_in_another_folder_keeps_its_copy(client, tables, second):  # noqa: F811
    add(client, second)
    sync(client)
    (second / "Pay" / "Green.docx").write_bytes(b"half written")
    changes = state(client)["changes"]
    assert [n.replace("\\", "/") for n in changes["unreadable"]] == ["HR/Pay/Green.docx"] and changes["missing"] == []
    sync(client, *tables.rows)
    assert len(tables.rows) == 4


def test_paths_that_are_refused(client, folder, tables, second):  # noqa: F811
    first, _ = folder
    (first / "Sub").mkdir()
    for path, reason in [("", "full path"), ("SOP", "full path"), (second / "none", "not found"),
                         (second / "Red.docx", "not found"), (first, "already"), (f"{first}\\", "already"),
                         (first / "Sub" / "..", "already"), (first / "Sub", "inside"), (first.parent, "contains")]:
        reply = add(client, path)
        assert reply.status_code == 400 and reason in reply.json()["detail"], path
    assert tables.folders == []


def test_all_off_or_none_set(client, folder, tables, monkeypatch, second):  # noqa: F811
    monkeypatch.setenv("SOP_DIR", "")
    assert "no SOP folder" in state(client)["reason"] and state(client)["folders"] == []
    assert add(client, second).status_code == 201 and len(tables.folders) == 1
    client.put(f"/api/sops/folders/{tables.folders[0].id}", json={"active": False})
    status = state(client)
    assert "disabled" in status["reason"] and len(status["folders"]) == 1  # shown, to switch it on again
    assert client.post("/api/sops/sync", json={}).status_code == 400


def test_problems_and_rights(client, tables, second, monkeypatch):  # noqa: F811
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    assert add(client, second).status_code == 503 and state(client)["folders"] is None
    tables.error = None
    monkeypatch.setenv("SOP_SOURCE", "")
    assert add(client, second).status_code == 400
    monkeypatch.setenv("APP_PASSWORD", "pw")
    user = {"Authorization": f"Bearer {auth.issue_token('user')}"}
    for headers, code in [({}, 401), (user, 403)]:
        assert client.post("/api/sops/folders", json={"path": str(second)}, headers=headers).status_code == code
        assert client.put("/api/sops/folders/1", json={"active": True}, headers=headers).status_code == code
        assert client.delete("/api/sops/folders/1", headers=headers).status_code == code
    assert tables.folders == []


def test_a_table_that_does_not_exist_yet_is_an_empty_list(monkeypatch):
    class Cursor:
        def execute(self, *_, **__):
            raise RuntimeError("ORA-00942: table or view does not exist")

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

        rollback = close = commit

    monkeypatch.setenv("SOP_DB_SCHEMA", "CUSTOM")
    monkeypatch.setattr(sop_db, "connect", Connection)
    assert sop_db.load_folders() == ([], [])
