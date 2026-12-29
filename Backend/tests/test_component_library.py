"""The component library, with a fake database and a fake model (never the real ones)."""
import re
import zipfile
from io import BytesIO
from types import SimpleNamespace

import pytest

from app import component_import, component_library, components, embeddings, sop_db
from test_ai import TICKET
from test_ai_gemini import use_fake_gemini

np = pytest.importorskip("numpy")
D = component_library.DIMENSIONS


def vector(*wanted) -> bytes:
    v = np.full(D, 0.001, dtype="<f4")
    v[list(wanted)] = 1
    return (v / np.linalg.norm(v)).astype("<f4").tobytes()


def item(i, component, kind, name, title, text, pieces, status="APPROVED", module="PO", content=b"data"):
    row = (i, component, kind, name, "text/plain", len(content), title, f"About {title}", "purchase; order", "Report",
           module, status, "ok", text)
    return SimpleNamespace(row=row, pieces=pieces, content=content)


ITEMS = [
    item(1, 10, "CODE", "po_extract.sql", "PO Extract", "select * from po_headers_all", [vector(1), vector(2)]),
    item(2, 10, "DOCUMENT", "PO Extract.docx", "PO Extract", "How to run the extract", [vector(3)], content=b"x" * 3_000_000),
    item(3, 20, "CODE", "gl_journal.sql", "Journal Import", "journal interface", [vector(4)] * 900, "REJECTED", "GL"),
    item(4, 30, "TEMPLATE", "bank.xml", "Bank Statement", "bank statement upload", [vector(5)], "PENDING", "CM", b""),
]


class Lob:
    def __init__(self, content):
        self.content = content

    def size(self):
        return len(self.content)

    def read(self, offset, amount):
        return self.content[offset - 1:offset - 1 + amount]


class Tables:
    """Answers the statements of component_library."""

    def __init__(self):
        self.items, self.error, self.sql, self.open = list(ITEMS), None, [], 0
        self.connection = self

    def __enter__(self):
        if self.error:
            raise self.error
        self.open += 1
        return self

    def __exit__(self, *_):
        self.open -= 1
        return False

    def execute(self, sql, parameters=None, **k):
        self.sql.append(" ".join(sql.split()))
        k = {**(parameters or {}), **k}
        if "nvl(sum" in sql:
            ids = [x.row[0] for x in self.items]
            self.rows = [(len(ids), max(ids, default=0), sum(ids))]
        elif "document_text" in sql:
            self.rows = [x.row for x in self.items]
        elif "c.embedding" in sql:
            self.rows = [(x.row[0], p) for x in self.items for p in x.pieces]
        elif "file_content" in sql:
            assert k["fetch_lobs"] is True
            self.rows = [(Lob(x.content) if x.content else None,) for x in self.items if x.row[0] == k["i"]]
        else:
            self.rows = []

    def __iter__(self):
        return iter(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


@pytest.fixture
def tables(monkeypatch, tmp_path):
    fake = Tables()
    monkeypatch.setattr(sop_db, "_session", lambda commit=False: fake)
    monkeypatch.setenv("SOP_DB_SCHEMA", "XXCUSTOM")
    monkeypatch.setenv("COMPONENTS_SOURCE", "oracle")
    monkeypatch.setenv("COMPONENTS_CACHE_DIR", str(tmp_path / "copy"))
    monkeypatch.setattr(embeddings, "embed", lambda texts: np.stack([
        np.frombuffer(vector(5 if "money" in t else 3 if "manual" in t else 100), dtype="<f4") for t in texts]))
    return fake


@pytest.fixture
def library(tables):
    component_library.refresh()
    return tables


def names(found):
    return [r["file_name"] for r in found["results"]]


def test_stats_and_filters(client, library):
    stats = client.get("/api/components/stats").json()
    assert (stats["files"], stats["components"], stats["approved"], stats["code"]) == (4, 3, 1, 2)
    assert stats["types"][0] == {"value": "CODE", "count": 2} and {"value": "PO", "count": 2} in stats["modules"]


def test_keywords_come_first_and_are_marked(client, library):
    found = client.get("/api/components/search", params={"q": "po_headers_all"}).json()
    assert names(found)[0] == "po_extract.sql" and found["mode"] == "AND"
    assert "\x02po_headers_all\x03" in found["results"][0]["snippet"]


def test_finds_by_meaning_and_one_long_file_does_not_hide_others(client, library):
    found = client.get("/api/components/search", params={"q": "money"}).json()
    assert names(found)[0] == "bank.xml" and found["mode"] == "MEANING"
    assert found["total"] == 4  # gl_journal.sql has 900 text pieces, but counts once


def test_filters_apply_to_both_rankings(client, library):
    assert names(client.get("/api/components/search", params={"q": "money", "module": "gl"}).json()) == ["gl_journal.sql"]
    params = {"q": "extract", "type": "CODE", "status": "APPROVED"}
    assert names(client.get("/api/components/search", params=params).json()) == ["po_extract.sql"]
    assert client.get("/api/components/search", params={"q": "x", "module": "none"}).json()["total"] == 0


def test_pages(client, library):
    pages = [names(client.get("/api/components/search", params={"q": "extract", "size": 2, "page": p}).json()) for p in (1, 2, 3)]
    assert [len(p) for p in pages] == [2, 2, 0] and len(set(pages[0] + pages[1])) == 4


@pytest.mark.parametrize("q", ['"', "a OR", "x*", "NEAR(", "' or 1=1 --", '"unclosed', "...", "%"])
def test_odd_searches_do_not_fail(client, library, q):
    assert client.get("/api/components/search", params={"q": q}).status_code == 200


def test_works_without_the_model(client, library, monkeypatch):
    def unavailable(texts):
        raise embeddings.Unavailable("The semantic search model is not installed (see README).")

    monkeypatch.setattr(embeddings, "embed", unavailable)
    found = client.get("/api/components/search", params={"q": "journal"}).json()
    assert names(found) == ["gl_journal.sql"] and "Only keywords" in found["note"]


def test_gemini_terms_are_used_for_keywords_only(client, library, monkeypatch):
    fake = use_fake_gemini(monkeypatch, SimpleNamespace(text='{"search_terms": ["journal", "interface"]}', prompt_feedback=None))
    found = client.get("/api/components/search", params={"q": "book money entries"}).json()
    assert found["terms"] == "journal interface" and set(names(found)[:2]) == {"gl_journal.sql", "bank.xml"}
    client.get("/api/components/search", params={"q": "book money entries", "page": 2})
    assert len(fake.calls) == 1
    use_fake_gemini(monkeypatch, error=RuntimeError("down"))
    found = client.get("/api/components/search", params={"q": "other money"}).json()
    assert found["terms"] is None and names(found)[0] == "bank.xml"


def test_detail(client, library, monkeypatch):
    found = client.get("/api/components/files/1").json()
    assert found["comp_name"] == "PO Extract" and found["preview"] == "select * from po_headers_all"
    assert [o["file_name"] for o in found["other_files"]] == ["PO Extract.docx"] and found["preview_truncated"] is False
    assert component_library.detail(1, 6)["preview"] == "select" and component_library.detail(1, 6)["preview_truncated"]
    assert client.get("/api/components/files/99").status_code == 404


def test_download_and_zip(client, library):
    r = client.get("/api/components/files/2/download")
    assert r.content == b"x" * 3_000_000 and r.headers["content-length"] == "3000000" and "PO%20Extract.docx" in r.headers["content-disposition"]
    assert client.get("/api/components/files/4/download").content == b""  # nothing is stored for this one
    assert client.get("/api/components/files/99/download").status_code == 404
    with zipfile.ZipFile(BytesIO(client.get("/api/components/10/zip").content)) as z:
        assert z.namelist() == ["PO Extract.docx", "po_extract.sql"] and z.read("po_extract.sql") == b"data"
    assert client.get("/api/components/99/zip").status_code == 404
    assert library.open == 0  # every connection was closed


def test_database_down(client, library):
    library.error = sop_db.DatabaseError("Could not connect to the database (ORA-12541).")
    assert names(client.get("/api/components/search", params={"q": "journal"}).json())[0] == "gl_journal.sql"
    for path in ("/api/components/files/1/download", "/api/components/10/zip"):
        r = client.get(path)
        assert r.status_code == 503 and "ORA-12541" in r.json()["detail"]
    component_library.reset_for_tests()
    component_library.refresh()  # after a restart: the copy on disk is used
    assert component_library.current().stats["files"] == 4


def test_a_new_copy_is_made_when_the_tables_have_settled(library):
    first = component_library.version()
    library.items.append(item(9, 40, "CODE", "new.sql", "New", "brand new", [vector(6)]))
    seen = component_library.refresh(first)
    assert component_library.version() == first  # perhaps files are still being stored
    component_library.refresh(seen)
    assert component_library.current().stats["files"] == 5
    assert len(list(component_library._folder().glob("search-*.db"))) == 1


def test_not_ready_and_switched_off(client, tables, monkeypatch):
    assert "prepared" in client.get("/api/components/stats").json()["detail"]
    tables.items = []
    component_library.refresh()
    assert "no components" in client.get("/api/components/search", params={"q": "x"}).json()["detail"]
    monkeypatch.delenv("COMPONENTS_SOURCE")
    assert "switched off" in client.get("/api/components/stats").json()["detail"]


def test_tickets_use_the_library(client, library, monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "demo")
    monkeypatch.setattr(components, "client", lambda timeout: pytest.fail("RCA must not be asked"))
    body = client.post("/api/ai/analyze", json={"ticket": TICKET}).json()
    first = body["components"][0]
    assert first["name"] == "PO Extract" and first["description"] == "About PO Extract"
    assert {f["file_name"] for f in first["files"]} == {"po_extract.sql", "PO Extract.docx"}
    assert client.get("/api/components/status").json() == {"available": True, "components": 3, "reason": None}


def test_only_admin_may_browse(client, library, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "u")
    monkeypatch.setenv("ADMIN_PASSWORD", "a")
    status = {}
    for name, password in (("user", "u"), ("admin", "a")):
        token = client.post("/api/login", json={"username": name, "password": password}).json()["token"]
        status[name] = [client.get(f"/api/components/{p}", headers={"Authorization": f"Bearer {token}"}).status_code
                        for p in ("stats", "search?q=po", "files/1", "10/zip", "files/1/download", "status")]
    assert status == {"user": [403, 403, 403, 403, 200, 200], "admin": [200] * 6}
    assert client.get("/api/components/files/1/download").status_code == 401


def test_every_statement_is_limited_to_components(client, library):
    client.get("/api/components/files/1/download")
    used = [s for s in library.sql if "XXDOY_COMMON" in s]
    assert len(used) >= 4 and all("source = :s" in s for s in used)


# ---- The import ------------------------------------------------------------------------------


def test_keys_and_differences():
    def row(rowid, detail, name="a.sql", status="APPROVED"):
        return (rowid, 3, detail, "CODE", name, "text/plain", 10, "Component", None, None, None, "PO", status)

    files = component_import.as_items([row("r1", 7), row("r2", 7), row("r3", 8, name=None)])
    assert list(files) == ["component-7", "component-7-2", "component-8"] and files["component-8"]["file_name"] == "file_8"
    stored = {key: {c: item[c] for c in component_import.COLUMNS} for key, item in files.items()}
    assert component_import.compare(files, stored) == ({}, {}, {})
    files = component_import.as_items([row("other", 7), row("r2", 7, status="PENDING"), row("r4", 9)])
    new, changed, gone = component_import.compare(files, stored)
    assert (list(new), list(changed), list(gone)) == (["component-9"], ["component-7-2"], ["component-8"])


def test_storing_replaces_only_this_component(monkeypatch):
    pytest.importorskip("oracledb")
    monkeypatch.setenv("SOP_DB_SCHEMA", "XXCUSTOM")
    calls = []
    cursor = SimpleNamespace(setinputsizes=lambda *a, **k: None,
                             execute=lambda sql, *a, **k: calls.append((sql, a, k)),
                             executemany=lambda sql, rows: calls.append((sql, rows)))
    details = {**dict.fromkeys(component_import.COLUMNS), "detail_id": 7, "component_id": 3, "comp_name": "Component 3",
               "file_name": "file_7"}
    component_import.store(cursor, "component-7", details, None, "text", "text", [("piece", vector(1))] * 501)
    assert "source = :s" in calls[0][0] and calls[0][2] == {"k": "component-7", "s": "COMPONENT"}
    assert calls[1][1][0]["name"] == "Component 3" and calls[1][1][0]["file_name"] == "file_7"
    assert not re.search(r":\w+\b(?=[^,)\s])", calls[1][0])
    assert [len(c[1]) for c in calls[2:]] == [500, 1] and calls[2][1][0][4] == D
    assert calls[3][1][0][:2] == (calls[1][1][0]["document_id"], 500)


def test_a_changed_original_is_not_stored():
    cursor = SimpleNamespace(execute=lambda *a, **k: None, fetchone=lambda: (b"new content", 7))
    with pytest.raises(ValueError, match="changed"):
        component_import._read_original(cursor, "T", {"rowid": "r", "detail_id": 7, "blob_bytes": 3})
