"""SOP_SOURCE=oracle: the SOPs come from the tables. The database is a fake that keeps what sync() is given."""
import shutil

import pytest

from app import auth, embeddings, sop_db, sop_images, sops
from test_sop_pictures_db import FakeConnection, add_picture, folder, picture, search, wait_for  # noqa: F401
from test_sops import make_docx

np = pytest.importorskip("numpy")


class Tables:
    """Follows the rules of the real sync(): unchanged SOPs are left alone, gone ones removed unless in `keep`."""

    def __init__(self):
        self.rows, self.next_id, self.error, self.loads = {}, 1, None, 0
        self.folders, self.changes = [], []

    def check(self):
        if self.error:
            raise self.error

    def sync(self, documents, keep=frozenset()):
        self.check()
        if not documents:
            return {"stored": 0, "removed": 0, "unchanged": 0}
        stored = 0
        for d in documents:
            old = self.rows.get(d.key)
            if old and (old["doc"].content_hash, old["doc"].stored_as) == (d.content_hash, d.stored_as):
                continue
            self.rows[d.key] = {"id": self.next_id, "doc": d, "content": d.content(), "images": d.images()}
            self.next_id += 1
            stored += 1
        gone = set(self.rows) - {d.key for d in documents} - keep
        for key in gone:
            del self.rows[key]
        return {"stored": stored, "removed": len(gone), "unchanged": len(documents) - stored}

    def stored(self):
        self.check()
        return {key: sop_db.StoredRow(r["doc"].content_hash, r["doc"].stored_as, r["doc"].file_name)
                for key, r in self.rows.items()}

    def signature(self):
        self.check()
        return tuple(sorted((r["id"], key, r["doc"].content_hash) for key, r in self.rows.items()))

    def load_library(self, text_model, image_model):
        self.check()
        self.loads += 1
        return self.signature(), [
            sop_db.LibraryDocument(key, r["doc"].content_hash, r["doc"].file_name, r["doc"].folder, r["doc"].text,
                                   np.stack([v for _, v in r["doc"].chunks]), [(i.hash, i.vector) for i in r["images"]])
            for key, r in self.rows.items()]

    def load_file(self, key):
        self.check()
        return self.rows[key]["content"] if key in self.rows else None

    def load_images(self, hashes):
        self.check()
        return {i.hash: i.content for r in self.rows.values() for i in r["images"] if i.hash in hashes}

    def load_folders(self):
        self.check()
        return list(self.folders), list(self.changes)

    def record(self, path, action):
        self.changes.insert(0, sop_db.FolderChange(path, action, "2026-12-29T10:00:00+00:00"))

    def add_folders(self, folders):
        self.check()
        for path, main in folders:
            self.folders.append(sop_db.FolderRow(sop_db.next_document_id(), path, True, main))
            self.record(path, "ADDED")
        return [f.id for f in self.folders[-len(folders):]]

    def set_folder_active(self, folder_id, active):
        self.check()
        for f in self.folders:
            if f.id == folder_id:
                f.active = active
                self.record(f.path, "ENABLED" if active else "DISABLED")
                return True
        return False

    def remove_folder(self, folder_id):
        self.check()
        for f in self.folders:
            if f.id == folder_id:
                self.folders.remove(f)
                self.record(f.path, "REMOVED")
                return True
        return False

    def load_text_vectors(self, model):
        self.check()
        return {(key, r["doc"].content_hash): np.stack([v for _, v in r["doc"].chunks]) for key, r in self.rows.items()}


@pytest.fixture
def tables(folder, monkeypatch):  # noqa: F811
    """The tables, filled from the folder with Red.docx and Blue.docx."""
    fake = Tables()
    for name in ("sync", "stored", "signature", "load_library", "load_file", "load_images", "load_text_vectors",
                 "load_folders", "add_folders", "set_folder_active", "remove_folder"):
        monkeypatch.setattr(sop_db, name, getattr(fake, name))
    monkeypatch.setattr(sops, "RETRY_SECONDS", 0)
    monkeypatch.setenv("SOP_DB", "true")
    monkeypatch.setenv("SOP_SOURCE", "Oracle")
    assert sops.start_sync()
    finish()
    assert sops.status()["sops"] == 2
    yield fake
    with sops._extras_lock:  # let a running update finish before the fakes are taken away
        pass


def finish():
    wait_for(lambda: sops._database["state"] != "running" and not sops._extras_lock.locked())
    return sops._database


def sync(client, *remove):
    assert client.post("/api/sops/sync", json={"remove": list(remove)}).status_code == 202
    return finish()


def names(items):
    return [i["file_name"] for i in items]


def ids(client):
    return {s["name"]: s["id"] for s in client.get("/api/sops").json()["sops"]}


def test_everything_works_without_the_folder(client, folder, tables, monkeypatch):  # noqa: F811
    path, calls = folder
    original = (path / "Red.docx").read_bytes()
    monkeypatch.setenv("SOP_DIR", "")
    sops.reset_for_tests()
    before = dict(calls)

    red = ids(client)["Red"]
    assert client.get(f"/api/sops/{red}").json()["text"] == "Red screen."
    download = client.get(f"/api/sops/{red}/download")
    assert download.content == original and "Red.docx" in download.headers["content-disposition"]
    assert [s.name for s in sops.find("Red")][0] == "Red"
    assert calls["pictures"] == before["pictures"] and calls["text"] == before["text"] + 1  # only the ticket itself
    match = search(client, picture((230, 20, 10))).json()["matches"][0]
    assert match["name"] == "Red" and match["thumbnail"].startswith("data:image/jpeg;base64,")
    status = sops.status()
    assert status["source"] == "oracle" and status["semantic"] is True and status["pictures"] == 2


def test_ids_are_the_same_as_when_reading_the_folder(client, tables, monkeypatch):
    from_oracle = ids(client)
    monkeypatch.setenv("SOP_SOURCE", "")
    sops.reset_for_tests()
    assert ids(client) == from_oracle


def test_nothing_reaches_the_tables_until_someone_synchronises(client, folder, tables):  # noqa: F811
    path, _ = folder
    make_docx(path / "Green.docx", ["Green screen."])
    make_docx(path / "Red.docx", ["Red screen, second edition."])
    (path / "Blue.docx").unlink()
    status = client.get("/api/sops/sync").json()
    changes = status["changes"]
    assert status["available"] and not status["running"] and status["folders"] == [
        {"id": 0, "path": str(path), "active": True, "found": True}] and status["folder_history"] == []
    assert names(changes["new"]) == ["Green.docx"] and names(changes["changed"]) == ["Red.docx"]
    assert names(changes["missing"]) == ["Blue.docx"] and changes["moved"] == [] and changes["unchanged"] == 0
    assert set(ids(client)) == {"Red", "Blue"}  # looking changed nothing

    result = sync(client)
    assert result["state"] == "ready" and result["stored"] == 2 and result["removed"] == 0 and result["finished_at"]
    assert set(ids(client)) == {"Red", "Green", "Blue"}  # Blue was not confirmed, so it stays
    assert "second" in client.get(f"/api/sops/{ids(client)['Red']}").json()["text"]

    missing = client.get("/api/sops/sync").json()["changes"]["missing"]
    assert sync(client, missing[0]["id"])["removed"] == 1
    assert set(ids(client)) == {"Red", "Green"}
    changes = client.get("/api/sops/sync").json()["changes"]
    assert changes == {"new": [], "changed": [], "moved": [], "missing": [], "unreadable": [], "unchanged": 2}


def test_a_moved_file_is_not_stored_twice(client, folder, tables):  # noqa: F811
    path, _ = folder
    (path / "Old").mkdir()
    (path / "Blue.docx").rename(path / "Old" / "Blue screen.docx")
    changes = client.get("/api/sops/sync").json()["changes"]
    assert names(changes["moved"]) == ["Blue screen.docx"] and changes["new"] == changes["missing"] == []
    sync(client)
    assert set(ids(client)) == {"Red", "Blue screen"}


def test_sops_in_the_folder_are_never_removed_by_id(client, tables):
    assert sync(client, *ids(client).values())["removed"] == 0
    assert set(ids(client)) == {"Red", "Blue"}


def test_a_file_that_cannot_be_read_keeps_its_stored_copy(client, folder, tables):  # noqa: F811
    path, _ = folder
    blue = ids(client)["Blue"]
    (path / "Blue.docx").write_bytes(b"half written")
    changes = client.get("/api/sops/sync").json()["changes"]
    assert changes["unreadable"] == ["Blue.docx"] and changes["missing"] == []
    sync(client, blue)
    assert "Blue" in ids(client)


def test_a_missing_or_empty_folder_changes_nothing(client, folder, tables):  # noqa: F811
    path, _ = folder
    for name in ("Red.docx", "Blue.docx"):
        (path / name).unlink()
    assert "no SOPs" in client.get("/api/sops/sync").json()["reason"]
    sync(client, *ids(client).values())
    assert len(tables.rows) == 2
    shutil.rmtree(path)
    assert "not found" in client.get("/api/sops/sync").json()["reason"]
    assert client.post("/api/sops/sync", json={}).status_code == 400
    assert set(ids(client)) == {"Red", "Blue"}


def test_only_one_run_at_a_time(client, tables, monkeypatch):
    monkeypatch.setattr(sops, "_database", {"state": "running"})
    assert client.get("/api/sops/sync").json()["running"] is True
    assert client.post("/api/sops/sync", json={}).status_code == 409


def test_sync_says_what_is_switched_off(client, tables, monkeypatch):
    monkeypatch.setenv("SOP_DB", "false")
    assert "SOP_DB" in client.get("/api/sops/sync").json()["reason"]
    monkeypatch.setenv("SOP_SOURCE", "")
    assert "SOP_SOURCE" in client.get("/api/sops/sync").json()["reason"]
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert client.get("/api/sops/sync").status_code == client.post("/api/sops/sync", json={}).status_code == 401
    user = {"Authorization": f"Bearer {auth.issue_token('user')}"}
    assert client.post("/api/sops/sync", json={}, headers=user).status_code == 403


def test_sync_reports_a_database_problem(client, folder, tables):  # noqa: F811
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    assert "ORA-12541" in client.get("/api/sops/sync").json()["reason"]
    result = sync(client)
    assert result["state"] == "failed" and "ORA-12541" in result["reason"]


def test_unchanged_tables_are_not_loaded_again(client, tables):
    ids(client)
    loads = tables.loads
    for _ in range(5):
        ids(client)
    assert tables.loads == loads


def test_goes_on_with_the_loaded_sops_when_the_database_stops(client, tables):
    red = ids(client)["Red"]
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    assert set(ids(client)) == {"Red", "Blue"} and "ORA-12541" in sops.status()["source_note"]
    assert "ORA-12541" in client.get(f"/api/sops/{red}/download").json()["detail"]
    match = search(client, picture("red")).json()["matches"][0]
    assert match["name"] == "Red" and match["thumbnail"] == ""
    tables.error = None
    assert sops.status()["source_note"] is None


def test_says_so_when_the_database_was_never_reached(client, tables):
    sops.reset_for_tests()
    tables.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    body = client.get("/api/sops").json()
    assert body["sops"] == [] and "ORA-12541" in body["note"] and sops.enabled()


def test_a_missing_picture_model_does_not_remove_stored_pictures(client, folder, tables, monkeypatch):  # noqa: F811
    path, _ = folder

    def unavailable(contents):
        raise embeddings.Unavailable("The image search model is not installed (see README).")

    monkeypatch.setattr(sop_images, "embed", unavailable)
    make_docx(path / "Red.docx", ["Changed."])
    add_picture(path / "Red.docx", "a.png", picture("red"))
    result = sync(client)
    assert result["state"] == "failed" and "not installed" in result["reason"]
    assert all(r["images"] for r in tables.rows.values()) and sops.status()["pictures"] == 2


def test_sync_keeps_unreadable_and_removes_gone(monkeypatch):
    connection = FakeConnection(rows=[("a", "h", "r"), ("b", "h", "r"), ("c", "h", "r")])
    deleted = []
    execute = connection.fake.execute
    connection.fake.execute = lambda sql, *a, **k: deleted.append(k["k"]) if sql.startswith("delete") else execute(sql)
    connection.commit = connection.close = lambda: None
    monkeypatch.setenv("SOP_DB_SCHEMA", "XXCUSTOM")
    monkeypatch.setattr(sop_db, "connect", lambda: connection)
    pytest.importorskip("oracledb")
    document = sop_db.StoredDocument("a", "a", "a.docx", "", "h", None, "", [], None, "r")
    assert sop_db.sync([document], frozenset({"b"})) == {"stored": 0, "removed": 1, "unchanged": 1}
    assert deleted == ["c"]
