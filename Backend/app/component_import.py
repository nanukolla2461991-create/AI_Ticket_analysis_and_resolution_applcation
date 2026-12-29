"""Copy the reusable components from PMS_LIVE, where they are kept, into the common Oracle tables (sop_db.py).

    .venv314\\Scripts\\python -m app.component_import            store new and changed files
    .venv314\\Scripts\\python -m app.component_import --remove   also remove files that PMS_LIVE no longer has

The "Component sync" tab (component_sync.py) does the same from the app. PMS_LIVE is only read. Its connection is
PMS_USER, PMS_PASSWORD, PMS_DSN, PMS_TABLE (the files) and PMS_HEADER_TABLE (the components) in Backend/.env.

A file has changed if any of its details or its size is different. PMS_LIVE does not keep the date of a change, so a
file that is replaced by one with the same name and exactly the same size is not noticed.

Each file is committed on its own, so an interrupted run continues where it stopped.
"""

import argparse
import hashlib
import json
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

from . import component_text, embeddings, sop_db
from .component_library import SOURCE, TEXT_MODEL

SETTINGS = ("PMS_USER", "PMS_PASSWORD", "PMS_DSN", "PMS_TABLE", "PMS_HEADER_TABLE")
WORKERS = 2
WRITE_TIMEOUT = 3_600_000  # ms for one statement: the largest file is over 300 MB, and the connection can be slow
READ_TIMEOUT = 900_000
BIG_FILE = 40_000_000  # files over this are copied one at a time: each is held in memory
# The user's quota, the tablespace, or the 12 GB of the free edition is full.
SPACE_ERRORS = {"ORA-01536", "ORA-01652", "ORA-01653", "ORA-01654", "ORA-01658", "ORA-01659", "ORA-01683", "ORA-01688",
                "ORA-01691", "ORA-01692", "ORA-12954"}
NO_SPACE = "The database has no more space, so the rest was not tried."

# Our name of each detail -> the column of the common tables. A difference in any of them means that a file has changed.
COLUMNS = {"component_id": "component_id", "detail_id": "component_detail_id", "attachment_type": "attachment_type",
           "file_name": "file_name", "mime_type": "mime_type", "blob_bytes": "file_size", "comp_name": "name",
           "comp_description": "description", "comp_keywords": "keywords", "comp_type": "component_type",
           "module": "module", "comp_status": "status"}


# ---- PMS_LIVE --------------------------------------------------------------------------------


def settings() -> dict[str, str]:
    found = {name: os.getenv(name, "").strip() for name in SETTINGS}
    if missing := [name for name, value in found.items() if not value]:
        raise sop_db.DatabaseError(f"{', '.join(missing)} must be set in Backend/.env to read the components.")
    for name in ("PMS_TABLE", "PMS_HEADER_TABLE"):  # they go into the SQL text
        if not re.fullmatch(r"[A-Za-z][\w$#]*(\.[A-Za-z][\w$#]*)?", found[name]):
            raise sop_db.DatabaseError(f"{name} in Backend/.env is not a valid table name.")
    return found


def source_name() -> str:
    """The schema with the original components, for the page."""
    table = settings()["PMS_TABLE"].upper()
    return table.split(".")[0] if "." in table else settings()["PMS_USER"].upper()


class source_session:
    """A cursor on a new connection to PMS_LIVE, with database errors turned into DatabaseError."""

    def __enter__(self):
        import oracledb

        wanted = settings()
        dsn = wanted["PMS_DSN"]
        if "?" not in dsn and "(" not in dsn:
            dsn += "?connect_timeout=15&transport_connect_timeout=10"
        try:
            self.connection = oracledb.connect(user=wanted["PMS_USER"], password=wanted["PMS_PASSWORD"], dsn=dsn)
        except oracledb.Error as exc:
            raise sop_db.DatabaseError(f"Could not connect to PMS_LIVE ({sop_db._reason(exc)}).") from exc
        oracledb.defaults.fetch_lobs = False
        self.connection.call_timeout = READ_TIMEOUT
        return self.connection.cursor()

    def __exit__(self, kind, exc, trace):
        try:
            self.connection.close()
        except Exception:
            pass
        if exc is not None and type(exc).__module__.startswith("oracledb"):
            raise sop_db.DatabaseError(f"PMS_LIVE reported a problem ({sop_db._reason(exc)}).") from exc
        return False


def as_items(rows) -> dict[str, dict]:
    """Our key -> the file's details as they are stored. `rows`: the row's id, then the details in COLUMNS' order."""
    files, seen = {}, {}
    for rowid, *details in rows:
        item = dict(zip(COLUMNS, details), rowid=rowid)
        item["file_name"] = (item["file_name"] or f"file_{item['detail_id']}")[:400]
        item["comp_name"] = (item["comp_name"] or f"Component {item['component_id']}")[:400]
        n = seen[item["detail_id"]] = seen.get(item["detail_id"], 0) + 1  # a few numbers are used twice
        files[f"component-{item['detail_id']}" + (f"-{n}" if n > 1 else "")] = item
    return files


def read_source() -> dict[str, dict]:
    """Every file in PMS_LIVE, without its content."""
    wanted = settings()
    with source_session() as cursor:
        cursor.arraysize = 2000
        cursor.execute(f"""select rowidtochar(d.rowid), d.component_id, d.component_detail_id, d.attachment_type, d.file_name,
                             d.mime_type, nvl(dbms_lob.getlength(d.upload_document), 0), h.name, h.description, h.keywords,
                             h.type, h.module, h.status
                           from {wanted['PMS_TABLE']} d
                           left join {wanted['PMS_HEADER_TABLE']} h on h.component_id = d.component_id
                           order by d.component_detail_id, d.rowid""")
        return as_items(cursor.fetchall())


def _read_original(cursor, table: str, item: dict) -> bytes | None:
    cursor.execute(f"select upload_document, component_detail_id from {table} where rowid = chartorowid(:r)", r=item["rowid"])
    found = cursor.fetchone()
    content = found[0] if found else None
    if not found or found[1] != item["detail_id"] or len(content or b"") != item["blob_bytes"]:
        raise ValueError("it was changed in PMS_LIVE at the same moment; the next run saves it")
    return content or None


# ---- The common tables -----------------------------------------------------------------------


def stored_files() -> dict[str, dict]:
    """Our key -> the details that the tables have."""
    with sop_db._session() as cursor:
        cursor.arraysize = 2000
        cursor.execute(f"select document_key, {', '.join(COLUMNS.values())} from {sop_db.schema()}.{sop_db.PREFIX}_DOCUMENTS "
                       "where source = :s", s=SOURCE)
        return {key: dict(zip(COLUMNS, details)) for key, *details in cursor}


def compare(files: dict[str, dict], stored: dict[str, dict]) -> tuple[dict, dict, dict]:
    """(new files, changed files, files that only the tables have), by key."""
    new = {key: item for key, item in files.items() if key not in stored}
    changed = {key: item for key, item in files.items()
               if key in stored and any(item[c] != stored[key][c] for c in COLUMNS)}
    return new, changed, {key: item for key, item in stored.items() if key not in files}


def remove_files(keys: list[str]) -> None:
    if not keys:
        return
    with sop_db._session(commit=True) as cursor:
        for key in keys:
            cursor.execute(f"delete from {sop_db.schema()}.{sop_db.PREFIX}_DOCUMENTS "
                           "where document_key = :k and source = :s", k=key, s=SOURCE)


def store(cursor, key: str, item: dict, content: bytes | None, text: str, text_status: str,
          chunks: list[tuple[str, bytes]]) -> None:
    import oracledb

    s = sop_db.schema()
    cursor.execute(f"delete from {s}.{sop_db.PREFIX}_DOCUMENTS where document_key = :k and source = :s", k=key, s=SOURCE)
    document_id = sop_db.next_document_id()
    described = json.dumps([item[c] for c in COLUMNS], ensure_ascii=True)
    row = {"document_id": document_id, "source": SOURCE, "document_key": key,
           "content_hash": hashlib.sha256(described.encode() + (content or b"")).hexdigest(), "stored_as": TEXT_MODEL,
           "file_content": content, "document_text": text, "text_status": text_status[:200],
           **{column: item[c] for c, column in COLUMNS.items()}}
    cursor.setinputsizes(file_content=oracledb.DB_TYPE_BLOB, document_text=oracledb.DB_TYPE_CLOB)
    cursor.execute(f"insert into {s}.{sop_db.PREFIX}_DOCUMENTS ({', '.join(row)}) "
                   f"values ({', '.join(':' + c for c in row)})", row)
    for start in range(0, len(chunks), 500):
        cursor.setinputsizes(None, None, oracledb.DB_TYPE_CLOB, None, None, oracledb.DB_TYPE_BLOB)
        cursor.executemany(sop_db.INSERT_CHUNK.format(s=s),
                           [(document_id, start + n, piece, TEXT_MODEL, len(vector) // 4, vector)
                            for n, (piece, vector) in enumerate(chunks[start:start + 500])])


# ---- Copying ---------------------------------------------------------------------------------


class Copier:
    """Copies files with a few threads, the small ones first."""

    def __init__(self, files: dict[str, dict]):
        self.table = settings()["PMS_TABLE"]
        self.todo: queue.Queue = queue.Queue()
        for key, item in sorted(files.items(), key=lambda f: f[1]["blob_bytes"]):
            self.todo.put((key, item))
        self.total, self.done, self.bytes, self.started = len(files), 0, 0, time.time()
        self.saved, self.problems, self.no_space = [], {}, False  # keys; key -> why not
        self.lock, self.big = threading.Lock(), threading.Lock()

    def copy(self, key: str, item: dict, read, write) -> None:
        content = _read_original(read, self.table, item)
        text, status = component_text.extract(item["file_name"], content)
        parts = component_text.pieces(item, text)
        vectors = embeddings.embed(parts)
        store(write, key, item, content, text, status, [(p, sop_db._blob(v)) for p, v in zip(parts, vectors)])
        write.connection.commit()

    def work(self) -> None:
        with source_session() as read, sop_db._session() as write:
            write.connection.call_timeout = WRITE_TIMEOUT
            while True:
                try:
                    key, item = self.todo.get_nowait()
                except queue.Empty:
                    return
                problem = None
                try:
                    if item["blob_bytes"] > BIG_FILE:
                        with self.big:
                            self.copy(key, item, read, write)
                    else:
                        self.copy(key, item, read, write)
                except Exception as exc:
                    problem = str(exc) if isinstance(exc, (ValueError, embeddings.Unavailable)) else sop_db._reason(exc)
                self.report(key, item, problem)
                if problem:
                    if problem in SPACE_ERRORS:
                        self.stop()
                    write.connection.rollback()  # fails if the connection is lost: this worker then ends

    def stop(self) -> None:
        """Every other file would fail too, and filling the database up can stop the other applications in it."""
        self.no_space = True
        while True:
            try:
                self.todo.get_nowait()
            except queue.Empty:
                return

    def report(self, key: str, item: dict, problem: str | None) -> None:
        with self.lock:
            self.done += 1
            self.bytes += item["blob_bytes"]
            if problem:
                self.problems[key] = problem
                print(f"  {key} ({item['file_name']}) was not stored: {problem}", flush=True)
            else:
                self.saved.append(key)
            if self.done % 200 == 0 or self.done == self.total:
                print(f"  {self.done} of {self.total} files, {self.bytes / 1e6:.0f} MB, "
                      f"{time.time() - self.started:.0f} s", flush=True)

    def run(self) -> None:
        threads = [threading.Thread(target=self._guarded, daemon=True) for _ in range(min(WORKERS, self.total))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def _guarded(self) -> None:
        try:
            self.work()
        except Exception as exc:
            print(f"  A worker stopped: {sop_db._reason(exc)}", flush=True)


def copy_files(files: dict[str, dict], started=None) -> Copier:
    """Store these files. `started` is called with the Copier just before the copying, to follow the progress."""
    embeddings.embed(["ready"])  # without the model no file can be stored; say so once
    copier = Copier(files)
    if started:
        started(copier)
    copier.run()
    return copier


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    parser = argparse.ArgumentParser(description="Copy the reusable components from PMS_LIVE into the common Oracle tables.")
    parser.add_argument("--remove", action="store_true", help="also remove files that PMS_LIVE no longer has")
    parser.add_argument("--limit", type=int, help="store at most this many files (for a trial)")
    options = parser.parse_args()

    files, stored = read_source(), stored_files()
    new, changed, gone = compare(files, stored)
    todo = {**new, **changed}
    print(f"PMS_LIVE has {len(files)} files, our tables have {len(stored)}: {len(new)} new, {len(changed)} changed, "
          f"{len(gone)} only in our tables", flush=True)
    if options.limit:
        todo = dict(list(todo.items())[:options.limit])
    failed = 0
    if todo:
        copier = copy_files(todo)
        failed = copier.total - len(copier.saved)
        if copier.no_space:
            print(NO_SPACE)
    if gone and options.remove and files:  # an empty source must not empty the tables
        remove_files(list(gone))
        print(f"Removed {len(gone)}")
    print(f"Done: {len(todo) - failed} stored, {failed} not stored")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
