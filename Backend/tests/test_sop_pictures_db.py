"""Pictures in SOPs and the Oracle copy, with a fake picture model and a fake database (never the real one)."""
import time
import zipfile
from io import BytesIO

import pytest

from app import embeddings, sop_db, sop_images, sops
from test_sops import make_docx

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")


def picture(color, size=(200, 120), kind="PNG") -> bytes:
    out = BytesIO()
    Image.new("RGB", size, color).save(out, kind)
    return out.getvalue()


def add_picture(path, name, content):
    with zipfile.ZipFile(path, "a") as z:
        z.writestr(f"word/media/{name}", content)


def wait_for(condition):
    for _ in range(200):
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out; status: {sops.status()}")


class FakeDatabase:
    def __init__(self):
        self.documents, self.synced, self.error = {}, [], None
        self.text, self.images = {}, {}

    def sync(self, documents, keep=frozenset()):
        if self.error:
            raise self.error
        for d in documents:
            self.text[(d.key, d.content_hash)] = np.stack([v for _, v in d.chunks])
            self.images |= {i.hash: i.vector for i in d.images()}
            assert d.content()
        self.synced.append(documents)
        return {"stored": len(documents), "removed": 0, "unchanged": 0}

    def load_text_vectors(self, model):
        if self.error:
            raise self.error
        return self.text

    def load_image_vectors(self, model):
        return self.images


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """Models: a text's vector depends on its length, a picture's on its average colour."""
    calls = {"text": 0, "pictures": 0}

    def embed_text(texts):
        calls["text"] += len(texts)
        rows = np.array([[1, len(t) % 7, len(t) % 3] for t in texts], dtype=np.float32)
        return rows / np.linalg.norm(rows, axis=1, keepdims=True)

    def embed_pictures(contents):
        calls["pictures"] += len(contents)
        rows = []
        for content in contents:
            image = sop_images._open(content)
            if image is None:
                raise ValueError("not a picture")
            rows.append(np.asarray(image, dtype=np.float32).mean(axis=(0, 1)) + 1)
        return np.stack([r / np.linalg.norm(r) for r in rows])

    monkeypatch.setattr(embeddings, "embed", embed_text)
    monkeypatch.setattr(sop_images, "embed", embed_pictures)
    make_docx(tmp_path / "Red.docx", ["Red screen."])
    add_picture(tmp_path / "Red.docx", "a.png", picture("red"))
    make_docx(tmp_path / "Blue.docx", ["Blue screen."])
    add_picture(tmp_path / "Blue.docx", "a.png", picture("blue"))
    monkeypatch.setenv("SOP_DIR", str(tmp_path))
    monkeypatch.setenv("SOP_SEMANTIC", "true")
    monkeypatch.setenv("SOP_IMAGES", "true")
    monkeypatch.setattr(sops, "REFRESH_SECONDS", 0)
    return tmp_path, calls


@pytest.fixture
def database(monkeypatch):
    fake = FakeDatabase()
    for name in ("sync", "load_text_vectors", "load_image_vectors"):
        monkeypatch.setattr(sop_db, name, getattr(fake, name))
    monkeypatch.setenv("SOP_DB", "true")
    return fake


def search(client, content):
    return client.post("/api/sops/pictures/search", files={"file": ("s.png", content, "image/png")})


def test_finds_the_sop_with_a_similar_picture(client, folder):
    wait_for(lambda: sops.status()["pictures"] == 2)
    body = search(client, picture((230, 20, 10), kind="JPEG")).json()
    assert [m["name"] for m in body["matches"]] == ["Red"] and body["note"] is None
    assert body["matches"][0]["thumbnail"].startswith("data:image/jpeg;base64,") and body["matches"][0]["similarity"] > 0.9
    assert search(client, picture("lime")).json()["matches"] == []


def test_bad_uploads(client, folder, monkeypatch):
    wait_for(lambda: sops.status()["pictures"] == 2)
    assert search(client, b"not a picture").status_code == 400
    monkeypatch.setattr("app.main.MAX_PICTURE_BYTES", 10)
    assert search(client, picture("red")).status_code == 413
    monkeypatch.setenv("APP_PASSWORD", "pw")
    assert search(client, picture("red")).status_code == 401


def test_says_why_there_is_no_picture_search(client, folder, monkeypatch):
    def unavailable(contents):
        raise embeddings.Unavailable("The image search model is not installed (see README).")

    monkeypatch.setattr(sop_images, "embed", unavailable)
    wait_for(lambda: "not installed" in (sops.status()["pictures_note"] or ""))
    assert "not installed" in search(client, picture("red")).json()["note"]
    assert client.get("/api/sops").json()["total"] == 2  # the rest still works


def test_extract_leaves_out_icons_repeats_and_unknown_formats(tmp_path):
    path = tmp_path / "x.docx"
    make_docx(path, ["Text"])
    for name, content in [("1.png", picture("red")), ("2.png", picture("red")), ("icon.png", picture("red", (40, 40))),
                          ("3.svg", b"<svg/>"), ("4.png", b"damaged"), ("5.jpeg", picture("blue", kind="JPEG"))]:
        add_picture(path, name, content)
    assert [p.name for p in sop_images.extract(path)] == ["1.png", "5.jpeg"]
    (tmp_path / "bad.pptx").write_bytes(b"x")
    assert sop_images.extract(tmp_path / "bad.pptx") == []


def test_sops_pictures_and_embeddings_are_stored(folder, database):
    wait_for(lambda: (sops.status()["database"] or {}).get("state") == "ready")
    documents = {d.name: d for d in database.synced[0]}
    assert set(documents) == {"Red", "Blue"}
    red = documents["Red"]
    assert red.file_name == "Red.docx" and red.text == "Red screen." and len(red.content_hash) == 64
    assert [t for t, _ in red.chunks] == ["Red", "Red\nRed screen."] and [i.name for i in red.images()] == ["a.png"]


def test_stored_embeddings_are_used_after_a_restart(folder, database):
    _, calls = folder
    wait_for(lambda: (sops.status()["database"] or {}).get("state") == "ready")
    assert calls == {"text": 4, "pictures": 2}
    sops.reset_for_tests()
    wait_for(lambda: (sops.status()["database"] or {}).get("state") == "ready")
    assert calls == {"text": 4, "pictures": 2} and sops.status()["semantic"] is True


def test_the_app_works_without_the_database(client, folder, database):
    database.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    wait_for(lambda: (sops.status()["database"] or {}).get("state") == "failed")
    status = sops.status()
    assert "ORA-12541" in status["database"]["reason"] and status["semantic"] is True and status["pictures"] == 2


# ---- sop_db itself, with a fake connection ------------------------------------------------


class FakeCursor:
    def __init__(self, rows=()):
        self.rows, self.sql = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def __iter__(self):
        return iter(self.rows)

    def execute(self, sql, *args, **kwargs):
        self.sql.append(" ".join(sql.split()))


class FakeConnection:
    def __init__(self, rows=()):
        self.fake = FakeCursor(rows)

    def cursor(self):
        return self.fake


def test_only_missing_tables_are_created_and_nothing_is_dropped(monkeypatch):
    monkeypatch.setenv("SOP_DB_SCHEMA", "xxcustom")
    connection = FakeConnection(rows=[("XXDOY_COMMON_DOCUMENTS",)])
    assert sop_db.create_tables(connection) == ["XXDOY_COMMON_CHUNKS", "XXDOY_COMMON_IMAGES", "XXDOY_COMMON_SOP_FOLDERS",
                                                "XXDOY_COMMON_SOP_FOLDER_HIST"]
    statements = connection.fake.sql[1:]
    assert all(s.startswith("create table XXCUSTOM.XXDOY_COMMON_") for s in statements) and len(statements) == 4


def test_the_tables_and_their_indexes_go_to_the_chosen_tablespace(monkeypatch):
    monkeypatch.setenv("SOP_DB_SCHEMA", "CUSTOM")
    monkeypatch.setenv("SOP_DB_TABLESPACE", "users")
    connection = FakeConnection()
    assert len(sop_db.create_tables(connection)) == 5
    statements = connection.fake.sql[1:]
    assert len(statements) == 6 and all(s.endswith(" TABLESPACE USERS") for s in statements)
    assert sum(s.count("USING INDEX TABLESPACE USERS") for s in statements) == 7  # five primary keys and two unique
    monkeypatch.setenv("SOP_DB_TABLESPACE", "x; drop table y")
    with pytest.raises(sop_db.DatabaseError):
        sop_db.create_tables(connection)


def test_document_ids_always_increase():
    ids = [sop_db.next_document_id() for _ in range(5000)]
    assert ids == sorted(set(ids)) and ids[-1] < 2**53  # the page reads them as JavaScript numbers


def test_sop_statements_never_touch_other_sources(monkeypatch):
    """The tables also hold the reusable components: an SOP synchronisation must not see or delete those."""
    connection = FakeConnection()
    connection.fake.fetchone = lambda: None
    connection.commit = connection.close = lambda: None
    monkeypatch.setenv("SOP_DB_SCHEMA", "XXCUSTOM")
    monkeypatch.setattr(sop_db, "connect", lambda: connection)
    pytest.importorskip("oracledb")
    sop_db.load_library("t", "i")
    sop_db.load_text_vectors("t")
    sop_db.stored()
    sop_db.load_file("a")
    sop_db.signature()
    connection.fake.rows = [("gone", "h", "r")]
    sop_db.sync([sop_db.StoredDocument("gone", "a", "a.docx", "", "h", None, "", [], None, "r"),
                 sop_db.StoredDocument("other", "a", "a.docx", "", "h", None, "", [], None, "r")][:1])
    connection.fake.rows = [("a", "h", "r"), ("gone", "h", "r")]
    sop_db.sync([sop_db.StoredDocument("a", "a", "a.docx", "", "h", None, "", [], None, "r")])
    statements = [s for s in connection.fake.sql if "XXDOY_COMMON_DOCUMENTS" in s]
    assert len(statements) >= 9 and any(s.startswith("delete") for s in statements)
    assert [s for s in statements if "source = :s" not in s] == []


@pytest.mark.parametrize("name", ["", "X; drop table y", "A B", "1X"])
def test_schema_names_are_checked(monkeypatch, name):
    monkeypatch.setenv("SOP_DB_SCHEMA", name)
    with pytest.raises(sop_db.DatabaseError):
        sop_db.schema()


def test_an_empty_folder_never_empties_the_tables(monkeypatch):
    monkeypatch.setattr(sop_db, "connect", lambda: pytest.fail("must not connect"))
    assert sop_db.sync([]) == {"stored": 0, "removed": 0, "unchanged": 0}


def test_errors_do_not_show_the_address():
    assert sop_db._reason(Exception("ORA-12541: Cannot connect. No listener at host 10.1.2.3 port 1521")) == "ORA-12541"


def test_vectors_survive_the_round_trip():
    vector = np.array([0.1, -0.5, 0.25], dtype=np.float32)
    assert (sop_db._vector(sop_db._blob(vector)) == vector).all()


@pytest.mark.skipif(not (sop_images.DEFAULT_DIR / "vision_model.onnx").is_file(), reason="the model is not installed")
def test_the_real_picture_model():
    pytest.importorskip("onnxruntime")
    a, b = sop_images.embed([picture("red"), picture("red", (400, 240), "JPEG")])
    assert a @ a == pytest.approx(1, abs=1e-4) and a @ b > 0.9
    with pytest.raises(ValueError):
        sop_images.embed([b"x"])
