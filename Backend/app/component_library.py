"""The reusable components: search, details and files, from the common Oracle tables (sop_db.py).

COMPONENTS_SOURCE=oracle in Backend/.env switches this on. component_import.py puts the components in the tables.

Searching goes through a copy on this computer (Backend/data/components, or COMPONENTS_CACHE_DIR): Oracle 19c has no
vector search, and the embeddings are too large to load for every search. The copy holds
  search-<version>.db     the details and texts, with a full-text index (SQLite FTS5)
  vectors-<version>.f32   the embeddings, one row per text piece, read from disk as needed
A background thread makes it, and makes a new one when the tables change. The original files are read from Oracle.

The search works like the Reusable Component Assistant's: a keyword ranking and a ranking by meaning, combined.
"""

import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import zipfile
from pathlib import Path

from . import embeddings, sop_db

log = logging.getLogger(__name__)

SOURCE = "COMPONENT"
TEXT_MODEL = "all-MiniLM-L6-v2/component-180"  # the model, and the size of the text pieces
DIMENSIONS = 384
DEFAULT_CACHE = Path(__file__).resolve().parents[1] / "data" / "components"
CHECK_SECONDS = 180
MARK_OPEN, MARK_CLOSE = "\x02", "\x03"  # around the words that were found; the page turns them into <mark>
PREVIEW_CHARS = 30_000
RANK = "bm25(files_fts, 5.0, 8.0, 4.0, 6.0, 1.0)"  # file name, component, description, keywords, text

SCHEMA = """
create table files (id integer primary key, component_id integer, attachment_type text, file_name text, mime_type text,
    blob_bytes integer, comp_name text, comp_description text, comp_keywords text, comp_type text, module text,
    comp_status text, extract_status text);
create index files_component on files (component_id);
create table pieces (first integer, file_id integer);
create table facts (name text primary key, value text);
create virtual table files_fts using fts5(file_name, comp_name, comp_description, comp_keywords, body,
    tokenize = 'porter unicode61');
"""
LISTED = ("f.id, f.component_id, f.attachment_type, f.file_name, f.comp_name, f.comp_type, f.module, f.comp_status, "
          "f.extract_status, f.blob_bytes")


class Unavailable(Exception):
    """The components can't be searched; the message is shown to the user."""


class Copy:
    """One finished copy on this computer. It never changes, so any number of threads can use it."""

    def __init__(self, folder: Path, version: str):
        import numpy as np

        self.version, self.path = version, folder / f"search-{version}.db"
        with self.connect() as db:
            facts = dict(db.execute("select name, value from facts"))
            spans = db.execute("select first, file_id from pieces order by first").fetchall()
        self.stats, count = json.loads(facts["stats"]), int(facts["vectors"])
        self.first_piece = np.array([first for first, _ in spans], dtype=np.int64)  # of each file
        self.file_ids = np.array([file_id for _, file_id in spans], dtype=np.int64)
        self.vectors = (np.memmap(folder / f"vectors-{version}.f32", dtype="<f4", mode="r", shape=(count, DIMENSIONS))
                        if count else np.zeros((0, DIMENSIONS), dtype="<f4"))

    def connect(self) -> "_Reader":
        return _Reader(self.path)


class _Reader:
    """A read-only connection that is closed at the end of the `with` block (sqlite3's own only commits)."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self) -> sqlite3.Connection:
        self.db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=10)
        self.db.row_factory = sqlite3.Row
        return self.db

    def __exit__(self, *_):
        self.db.close()


_current: Copy | None = None
_problem: str | None = None
_stop = threading.Event()


def enabled() -> bool:
    return os.getenv("COMPONENTS_SOURCE", "").strip().lower() == "oracle"


def _folder() -> Path:
    configured = os.getenv("COMPONENTS_CACHE_DIR", "").strip().strip('"')
    return Path(configured) if configured else DEFAULT_CACHE


def current() -> Copy:
    if _current is None:
        raise Unavailable(_problem or "The component library is being prepared. Try again in a few minutes.")
    return _current


def version() -> str | None:
    """Changes whenever other components are searched; the numbers of the files can then be different."""
    return _current.version if _current else None


# ---- The copy on this computer --------------------------------------------------------------


def _table(name: str) -> str:
    return f"{sop_db.schema()}.{sop_db.PREFIX}_{name}"


def _read_version(cursor) -> str:
    # A file that is stored again gets a new document_id, so these change with every change.
    cursor.execute(f"select count(*), nvl(max(document_id), 0), nvl(sum(document_id), 0) from {_table('DOCUMENTS')} "
                   "where source = :s", s=SOURCE)
    return "-".join(str(int(n)) for n in cursor.fetchone())


def _facts(db: sqlite3.Connection) -> dict:
    def count(what: str) -> int:
        return db.execute(f"select count(distinct component_id) from files {what}").fetchone()[0]

    stats = {"files": db.execute("select count(*) from files").fetchone()[0], "components": count(""),
             "approved": count("where comp_status = 'APPROVED'"),
             "code": db.execute("select count(*) from files where attachment_type = 'CODE'").fetchone()[0]}
    for column, name in (("attachment_type", "types"), ("comp_status", "statuses"), ("module", "modules")):
        stats[name] = [{"value": value, "count": n} for value, n in db.execute(
            f"select {column}, count(*) as n from files where trim({column}) <> '' group by {column} "
            "order by n desc limit 40")]
    return stats


def build(folder: Path) -> str:
    """Make a copy of what is in Oracle now. Returns its version."""
    folder.mkdir(parents=True, exist_ok=True)
    with sop_db._session() as cursor:
        cursor.execute("set transaction read only")  # everything as it is at one moment
        version = _read_version(cursor)
        making, vectors_file = folder / f"making-{version}.db", folder / f"vectors-{version}.f32"
        making.unlink(missing_ok=True)
        db = sqlite3.connect(making)
        try:
            db.executescript(SCHEMA)
            cursor.arraysize = 50
            cursor.execute(f"""select document_id, component_id, attachment_type, file_name, mime_type, file_size, name,
                                 description, keywords, component_type, module, status, text_status, document_text
                               from {_table('DOCUMENTS')} where source = :s""", s=SOURCE)
            for row in cursor:
                db.execute("insert into files values (?,?,?,?,?,?,?,?,?,?,?,?,?)", row[:13])
                db.execute("insert into files_fts (rowid, file_name, comp_name, comp_description, comp_keywords, body) "
                           "values (?,?,?,?,?,?)", (row[0], row[3] or "", row[6] or "", row[7] or "", row[8] or "",
                                                    row[13] or ""))
            count, file_id = 0, None
            cursor.arraysize = 1000
            cursor.execute(f"""select c.document_id, c.embedding from {_table('DOCUMENTS')} d
                               join {_table('CHUNKS')} c on c.document_id = d.document_id
                               where d.source = :s and c.model_name = :m order by c.document_id, c.chunk_no""",
                           s=SOURCE, m=TEXT_MODEL)
            with open(vectors_file, "wb") as out:
                for document_id, vector in cursor:
                    if len(vector) != DIMENSIONS * 4:
                        raise sop_db.DatabaseError("An embedding of a component has the wrong size.")
                    if document_id != file_id:
                        file_id = document_id
                        db.execute("insert into pieces values (?,?)", (count, file_id))
                    out.write(vector)
                    count += 1
            db.execute("insert into files_fts(files_fts) values ('optimize')")
            db.executemany("insert into facts values (?,?)", [("stats", json.dumps(_facts(db))), ("vectors", str(count))])
            db.commit()
        finally:
            db.close()
    os.replace(making, folder / f"search-{version}.db")  # its presence means that the copy is complete
    return version


def _finished(folder: Path) -> list[str]:
    found = sorted(folder.glob("search-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [p.stem.removeprefix("search-") for p in found]


def _open(version: str) -> None:
    """Use this copy, and delete the older ones."""
    global _current
    folder = _folder()
    _current = Copy(folder, version)
    for path in [*folder.glob("search-*.db"), *folder.glob("vectors-*.f32"), *folder.glob("making-*.db")]:
        if version not in path.name:
            try:
                path.unlink()
            except OSError:  # still in use by a search; it goes the next time
                pass


def refresh(seen: str | None = None) -> str | None:
    """Make a new copy if the tables have changed. `seen` is the version at the previous check: while files are being
    stored the version keeps changing, and a copy made then would soon be out of date. Returns the version seen now."""
    global _problem
    if _current is None and (finished := _finished(_folder())):
        _open(finished[0])  # usable at once, also without the database
    try:
        with sop_db._session() as cursor:
            version = _read_version(cursor)
        if version.startswith("0-"):
            if _current is None:
                _problem = "There are no components in the Oracle tables yet (see README)."
        elif _current is None or (version != _current.version and version == seen):
            log.info("Copying the components from Oracle")
            _open(build(_folder()))
            log.info("The component library is ready: %s files", _current.stats["files"])
        return version
    except (sop_db.DatabaseError, OSError, sqlite3.Error) as exc:
        reason = str(exc) if isinstance(exc, sop_db.DatabaseError) else "The copy on this computer could not be written."
        log.warning("The component library was not updated: %s", reason)
        _problem = reason
        return seen


def _watch() -> None:
    seen = None
    while True:
        try:
            seen = refresh(seen)
        except Exception:  # the next check may work
            log.exception("The component library was not updated")
        if _stop.wait(CHECK_SECONDS):
            return


def start() -> None:
    if enabled():
        _stop.clear()
        threading.Thread(target=_watch, name="component-library", daemon=True).start()


def stop() -> None:
    _stop.set()


# ---- Search ---------------------------------------------------------------------------------


def _fts(query: str, operator: str) -> str:
    """What the user typed as a safe full-text query: every word or "phrase" in quotes."""
    terms = re.findall(r'"([^"]+)"', query) + re.findall(r"[\w$#.]+", re.sub(r'"[^"]+"', " ", query))
    terms = [t.strip(".") for t in terms]
    return f" {operator} ".join(f'"{t}"' for t in terms if t)


def _by_meaning(copy: Copy, db: sqlite3.Connection, query: str, limit: int, where: str, values: list) -> list[int]:
    """The files closest in meaning, closest first. A file counts by its best text piece, so that a file with
    thousands of pieces does not push out the others."""
    import numpy as np

    if not len(copy.file_ids):
        return []
    scores = np.maximum.reduceat(copy.vectors @ embeddings.embed([query])[0].astype("float32"), copy.first_piece)
    ids = copy.file_ids
    if where:
        wanted = np.isin(ids, [row[0] for row in db.execute(f"select f.id from files f where {where}", values)])
        scores, ids = scores[wanted], ids[wanted]
    return [int(i) for i in ids[np.argsort(-scores, kind="stable")[:limit]]]


def search(query: str, page: int = 1, size: int = 20, type: str | None = None, status: str | None = None,
           module: str | None = None, terms: str | None = None) -> dict:
    """`terms`: better search words for the same request, used for the keywords; the meaning is taken from `query`."""
    copy, offset = current(), (page - 1) * size
    filters = [(c, v) for c, v in (("attachment_type", type), ("comp_status", status), ("module", module)) if v]
    where, values = " and ".join(f"upper(f.{c}) = upper(?)" for c, _ in filters), [v for _, v in filters]
    limit = min(max(size + offset, 100), 500)
    found, mode, note = [], "AND", None
    with copy.connect() as db:
        for mode in ("AND", "OR"):  # any of the words only when no file has all of them
            if not (text := _fts(terms or query, mode)):
                break
            found = db.execute(f"""select {LISTED}, snippet(files_fts, -1, ?, ?, ' ... ', 16) as snippet
                                   from files_fts join files f on f.id = files_fts.rowid
                                   where files_fts match ? {'and ' + where if where else ''} order by {RANK} limit ?""",
                               [MARK_OPEN, MARK_CLOSE, text, *values, limit]).fetchall()
            if found:
                break
        results = {row["id"]: dict(row) for row in found}
        scores = {row["id"]: 1 / (60 + rank) for rank, row in enumerate(found, 1)}
        try:
            near = _by_meaning(copy, db, query, limit, where, values)
        except embeddings.Unavailable as exc:
            near, note = [], f"Only keywords were used. {exc}"
        for rank, file_id in enumerate(near, 1):
            scores[file_id] = scores.get(file_id, 0) + 1 / (60 + rank)
        ranked = sorted(scores, key=scores.get, reverse=True)
        shown = ranked[offset:offset + size]
        for file_id in shown:
            if file_id not in results:
                results[file_id] = dict(db.execute(
                    f"select {LISTED}, substr(t.body, 1, 320) as snippet from files f join files_fts t on t.rowid = f.id "
                    "where f.id = ?", (file_id,)).fetchone())
    return {"results": [results[i] for i in shown], "total": len(ranked), "page": page, "size": size,
            "mode": "MEANING" if near and not found else mode, "note": note}


def detail(file_id: int, preview_chars: int = PREVIEW_CHARS) -> dict | None:
    with current().connect() as db:
        row = db.execute("select f.*, substr(t.body, 1, ?) as preview, length(t.body) as text_chars from files f "
                         "join files_fts t on t.rowid = f.id where f.id = ?", (preview_chars, file_id)).fetchone()
        if row is None:
            return None
        others = db.execute("select id, file_name, attachment_type, blob_bytes from files where component_id = ? "
                            "and id <> ? order by file_name", (row["component_id"], file_id)).fetchall()
    return {**dict(row), "preview": row["preview"] or "", "preview_truncated": (row["text_chars"] or 0) > preview_chars,
            "other_files": [dict(o) for o in others]}


# ---- The original files ---------------------------------------------------------------------


def _pieces(cursor, file_id: int):
    """The file's size, and a generator of its bytes; None if it is not in the tables. Files can be over 300 MB."""
    cursor.execute(f"select file_content from {_table('DOCUMENTS')} where document_id = :i and source = :s",
                   {"i": file_id, "s": SOURCE}, fetch_lobs=True)
    row = cursor.fetchone()
    if row is None:
        return None
    lob, piece = row[0], 1024 * 1024
    size = lob.size() if lob is not None else 0
    return size, (lob.read(at, piece) for at in range(1, size + 1, piece))


def open_file(file_id: int):
    """(name, type, size, generator of the bytes), or None. The database is reached before this returns, so that a
    problem gives a clear message and not a broken download."""
    with current().connect() as db:
        row = db.execute("select file_name, mime_type from files where id = ?", (file_id,)).fetchone()
    if row is None:
        return None
    session = sop_db._session()
    cursor = session.__enter__()
    try:
        found = _pieces(cursor, file_id)
    except BaseException as exc:
        session.__exit__(type(exc), exc, exc.__traceback__)
        raise
    if found is None:
        session.__exit__(None, None, None)
        return None

    def body():
        try:
            yield from found[1]
        finally:
            session.__exit__(None, None, None)

    return row["file_name"], row["mime_type"], found[0], body()


def zip_files(component_id: int):
    """All files of a component as a ZIP in a temporary file, open for reading; None if there are none."""
    with current().connect() as db:
        files = db.execute("select id, file_name from files where component_id = ? order by file_name",
                           (component_id,)).fetchall()
    if not files:
        return None
    out = tempfile.TemporaryFile()
    try:
        used = set()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive, sop_db._session() as cursor:
            for file_id, name in files:
                found = _pieces(cursor, file_id)
                if found is None:
                    raise Unavailable("The component has just been changed. Try again in a few minutes.")
                name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(" .") or f"file_{file_id}"
                if name.lower() in used:
                    name = f"{file_id}_{name}"
                used.add(name.lower())
                with archive.open(name, "w", force_zip64=True) as target:
                    for piece in found[1]:
                        target.write(piece)
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise


def reset_for_tests() -> None:
    global _current, _problem
    _current = _problem = None
