"""SOP documents, their images and their embeddings in the Oracle EBS database.

The tables are shared with the reusable components (component_import.py, component_library.py). The column "source"
tells them apart, so every statement here must be limited to SOURCE.

Oracle 19c can store embeddings but not search them (its VECTOR type needs 23ai or later), so they are stored
as BLOBs and compared in the app.

SOP_DB=true allows the app to save the SOPs of the folder (SOP_DIR) in the tables. SOP_SOURCE=oracle makes it read
the SOPs from the tables; the folder is then saved only when someone synchronises. Otherwise the app reads the
folder, and saves its changes in the background.

Settings in Backend/.env: SOP_DB, SOP_SOURCE, EBS_USER, EBS_PASSWORD, ORACLE_HOST, ORACLE_PORT (1521 if not set),
ORACLE_SERVICE_NAME (or, instead of these three, EBS_DSN as host:port/service), SOP_DB_SCHEMA (the
schema that holds the tables) and EBS_CLIENT_DIR (Oracle client folder; needed when the database requires
network encryption). SOP_DB_TABLESPACE: where to create the tables, if not in the user's default tablespace.

An embedding is a list of 4-byte floats, little-endian, scaled to length 1. The similarity of two is their
dot product.

Create the tables once:  .venv314\\Scripts\\python -m app.sop_db create
"""

import logging
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

PREFIX = "XXDOY_COMMON"
SOURCE = "SOP"
SHOWN_CHANGES = 50  # of the folder list; the table keeps all
# Added when the tables became common. All but "source" are used by components only.
COMMON_COLUMNS = {
    "source": "VARCHAR2(20 CHAR) DEFAULT 'SOP' NOT NULL",
    "component_id": "NUMBER",
    "component_detail_id": "NUMBER",
    "attachment_type": "VARCHAR2(30 CHAR)",
    "mime_type": "VARCHAR2(200 CHAR)",
    "description": "VARCHAR2(4000 CHAR)",
    "keywords": "VARCHAR2(2000 CHAR)",
    "component_type": "VARCHAR2(100 CHAR)",
    "module": "VARCHAR2(200 CHAR)",
    "status": "VARCHAR2(50 CHAR)",
    "text_status": "VARCHAR2(200 CHAR)",
}
TABLES = {
    f"{PREFIX}_DOCUMENTS": """(
        document_id    NUMBER NOT NULL,
        document_key   VARCHAR2(64 CHAR) NOT NULL,
        name           VARCHAR2(400 CHAR) NOT NULL,
        file_name      VARCHAR2(400 CHAR) NOT NULL,
        folder         VARCHAR2(1000 CHAR),
        content_hash   VARCHAR2(64 CHAR) NOT NULL,
        stored_as      VARCHAR2(400 CHAR) NOT NULL,
        file_size      NUMBER NOT NULL,
        file_content   BLOB,
        document_text  CLOB,
        creation_date  DATE DEFAULT SYSDATE NOT NULL,
        """ + ",\n        ".join(f"{name} {kind}" for name, kind in COMMON_COLUMNS.items()) + """,
        CONSTRAINT {p}_documents_pk PRIMARY KEY (document_id),
        CONSTRAINT {p}_documents_u1 UNIQUE (document_key))""",
    f"{PREFIX}_CHUNKS": """(
        document_id    NUMBER NOT NULL,
        chunk_no       NUMBER NOT NULL,
        chunk_text     CLOB NOT NULL,
        model_name     VARCHAR2(100 CHAR) NOT NULL,
        embedding_dim  NUMBER NOT NULL,
        embedding      BLOB NOT NULL,
        CONSTRAINT {p}_chunks_pk PRIMARY KEY (document_id, chunk_no),
        CONSTRAINT {p}_chunks_fk FOREIGN KEY (document_id)
            REFERENCES {s}.{p}_documents (document_id) ON DELETE CASCADE)""",
    f"{PREFIX}_IMAGES": """(
        document_id    NUMBER NOT NULL,
        image_no       NUMBER NOT NULL,
        image_name     VARCHAR2(400 CHAR),
        image_hash     VARCHAR2(64 CHAR) NOT NULL,
        image_content  BLOB NOT NULL,
        model_name     VARCHAR2(100 CHAR) NOT NULL,
        embedding_dim  NUMBER NOT NULL,
        embedding      BLOB NOT NULL,
        CONSTRAINT {p}_images_pk PRIMARY KEY (document_id, image_no),
        CONSTRAINT {p}_images_fk FOREIGN KEY (document_id)
            REFERENCES {s}.{p}_documents (document_id) ON DELETE CASCADE)""",
    f"{PREFIX}_SOP_FOLDERS": """(
        folder_id      NUMBER NOT NULL,
        folder_path    VARCHAR2(1000 CHAR) NOT NULL,
        active_flag    VARCHAR2(1 CHAR) DEFAULT 'Y' NOT NULL,
        main_flag      VARCHAR2(1 CHAR) DEFAULT 'N' NOT NULL,
        creation_date  DATE DEFAULT SYSDATE NOT NULL,
        CONSTRAINT {p}_sop_folders_pk PRIMARY KEY (folder_id),
        CONSTRAINT {p}_sop_folders_u1 UNIQUE (folder_path))""",
    f"{PREFIX}_SOP_FOLDER_HIST": """(
        change_id      NUMBER NOT NULL,
        folder_path    VARCHAR2(1000 CHAR) NOT NULL,
        action         VARCHAR2(20 CHAR) NOT NULL,
        change_date    TIMESTAMP WITH TIME ZONE DEFAULT SYSTIMESTAMP NOT NULL,
        CONSTRAINT {p}_sop_folder_hist_pk PRIMARY KEY (change_id))""",
}

_client_lock = threading.Lock()
_client_ready = False


# Finds what has changed in one source without reading the documents themselves.
SOURCE_INDEX = "create index {s}.{p}_documents_n1 on {s}.{p}_documents (source, document_id, document_key, content_hash)"


class DatabaseError(Exception):
    """The database can't be used; the message is safe to show."""


@dataclass
class StoredImage:
    name: str
    hash: str
    content: bytes
    vector: object


@dataclass
class StoredDocument:
    key: str
    name: str
    file_name: str
    folder: str
    content_hash: str
    content: object                  # function returning the file's bytes, called only when it must be stored
    text: str
    chunks: list[tuple[str, object]]  # (text, vector)
    images: object                   # function returning list[StoredImage], likewise
    stored_as: str                   # which models and rules made the embeddings; a change stores it again
    text_model: str = ""
    image_model: str = ""


def enabled() -> bool:
    return os.getenv("SOP_DB", "").strip().lower() in ("true", "1", "yes", "on")


def is_source() -> bool:
    """Whether the app reads the SOPs from the tables instead of the folder."""
    return os.getenv("SOP_SOURCE", "").strip().lower() == "oracle"


def schema() -> str:
    name = (os.getenv("SOP_DB_SCHEMA") or os.getenv("EBS_USER") or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9_$#]{0,127}", name):  # it goes into the SQL text, so nothing else is allowed
        raise DatabaseError("SOP_DB_SCHEMA in Backend/.env is not a valid schema name.")
    return name


def _in_tablespace(statement: str) -> str:
    """The CREATE statement with SOP_DB_TABLESPACE, if set, for the table or index and for a table's own indexes."""
    name = os.getenv("SOP_DB_TABLESPACE", "").strip().upper()
    if not name:
        return statement
    if not re.fullmatch(r"[A-Z][A-Z0-9_$#]{0,127}", name):
        raise DatabaseError("SOP_DB_TABLESPACE in Backend/.env is not a valid tablespace name.")
    statement = re.sub(r"((?:PRIMARY KEY|UNIQUE) \([^)]*\))", lambda m: f"{m[1]} USING INDEX TABLESPACE {name}", statement)
    return f"{statement} TABLESPACE {name}"


def _reason(exc: Exception) -> str:
    """The error code only: the full message can hold the address of the database."""
    code = re.search(r"(ORA|DPY|DPI)-\d+", str(exc))
    return code.group() if code else type(exc).__name__


def address() -> str:
    """host:port/service from ORACLE_HOST, ORACLE_PORT and ORACLE_SERVICE_NAME; EBS_DSN when none of them is set."""
    host, port, service = (os.getenv(n, "").strip() for n in ("ORACLE_HOST", "ORACLE_PORT", "ORACLE_SERVICE_NAME"))
    if not (host or port or service):
        return os.getenv("EBS_DSN", "").strip()
    if not (host and service):  # never mixed with EBS_DSN: that could reach another database than intended
        raise DatabaseError("ORACLE_HOST and ORACLE_SERVICE_NAME must both be set in Backend/.env.")
    port = port or "1521"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise DatabaseError("ORACLE_PORT in Backend/.env is not a valid port number.")
    return f"{host}:{port}/{service}"


def connect():
    global _client_ready
    user, password = (os.getenv(n, "").strip() for n in ("EBS_USER", "EBS_PASSWORD"))
    dsn = address()
    if not (user and password and dsn):
        raise DatabaseError("EBS_USER, EBS_PASSWORD, ORACLE_HOST and ORACLE_SERVICE_NAME are not all set in Backend/.env.")
    try:
        import oracledb
    except ImportError as exc:
        raise DatabaseError("The oracledb package is not installed.") from exc
    try:
        with _client_lock:
            if not _client_ready:
                folder = os.getenv("EBS_CLIENT_DIR", "").strip().strip('"')
                if folder:
                    oracledb.init_oracle_client(lib_dir=folder)
                oracledb.defaults.fetch_lobs = False
                _client_ready = True
        if "?" not in dsn and "(" not in dsn:  # don't hang for minutes when the server is unreachable
            dsn += "?connect_timeout=15&transport_connect_timeout=10"
        connection = oracledb.connect(user=user, password=password, dsn=dsn)
        connection.call_timeout = 120_000
        return connection
    except oracledb.Error as exc:
        raise DatabaseError(f"Could not connect to the database ({_reason(exc)}).") from exc


def check() -> None:
    """Connect and run a trivial query; raises DatabaseError if that fails."""
    connection = connect()
    try:
        connection.call_timeout = 15_000
        with connection.cursor() as cursor:
            cursor.execute("select 1 from dual")
            cursor.fetchone()
    except Exception as exc:
        raise DatabaseError(f"The database did not answer ({_reason(exc)}).") from exc
    finally:
        try:
            connection.close()
        except Exception:  # a broken connection can fail to close; the answer is already known
            log.debug("Closing the test connection failed", exc_info=True)


_id_lock = threading.Lock()
_last_id = 0


def next_document_id() -> int:
    """A new, higher number for each document: the time in microseconds. An identity column would need the CREATE
    SEQUENCE privilege. Should two programs ever pick the same number, the primary key refuses the second document
    and the next run stores it."""
    global _last_id
    with _id_lock:
        _last_id = max(time.time_ns() // 1000, _last_id + 1)
        return _last_id


def create_tables(connection) -> list[str]:
    """Create the tables that don't exist yet. Never changes or drops one. Returns the names created."""
    owner, created = schema(), []
    with connection.cursor() as cursor:
        cursor.execute("select table_name from all_tables where owner = :o and table_name like :t", o=owner, t=f"{PREFIX}%")
        existing = {name for name, in cursor}
        for table, columns in TABLES.items():
            if table not in existing:
                cursor.execute(_in_tablespace(f"create table {owner}.{table} " + columns.format(p=PREFIX.lower(), s=owner)))
                created.append(table)
                if table == f"{PREFIX}_DOCUMENTS":
                    cursor.execute(_in_tablespace(SOURCE_INDEX.format(p=PREFIX.lower(), s=owner)))
    return created


def _blob(vector) -> bytes:
    return vector.astype("<f4").tobytes()


def _vector(blob: bytes):
    import numpy as np

    return np.frombuffer(blob, dtype="<f4").astype("float32")


def load_text_vectors(model: str) -> dict[tuple[str, str], object]:
    """(sop key, content hash) -> matrix of its chunks' embeddings, in order."""
    import numpy as np

    s, rows = schema(), {}
    with _session() as cursor:
        cursor.arraysize = 500
        cursor.execute(f"""select d.document_key, d.content_hash, c.embedding from {s}.{PREFIX}_DOCUMENTS d
                           join {s}.{PREFIX}_CHUNKS c on c.document_id = d.document_id
                           where d.source = :s and c.model_name = :m order by d.document_id, c.chunk_no""",
                       s=SOURCE, m=model)
        for key, content_hash, blob in cursor:
            rows.setdefault((key, content_hash), []).append(_vector(blob))
    return {k: np.stack(v) for k, v in rows.items()}


def load_image_vectors(model: str) -> dict[str, object]:
    """Image hash -> embedding. The same picture in several SOPs needs to be worked out only once."""
    s = schema()
    with _session() as cursor:
        cursor.arraysize = 500
        cursor.execute(f"select image_hash, embedding from {s}.{PREFIX}_IMAGES where model_name = :m", m=model)
        return {image_hash: _vector(blob) for image_hash, blob in cursor}


@dataclass
class LibraryDocument:
    """An SOP as read from the tables, without the file itself."""
    key: str
    content_hash: str
    file_name: str
    folder: str
    text: str
    vectors: object = None            # matrix as in load_text_vectors; None = none made by the wanted model
    images: list[tuple[str, object]] = field(default_factory=list)  # (image hash, vector)


def _read_signature(cursor, s: str) -> tuple:
    # An SOP that is stored again gets a new document_id, so this changes with every change.
    cursor.execute(f"select document_id, document_key, content_hash from {s}.{PREFIX}_DOCUMENTS "
                   "where source = :s order by document_id", s=SOURCE)
    return tuple((int(i), key, content_hash) for i, key, content_hash in cursor)


def signature() -> tuple:
    """Changes whenever an SOP in the tables is added, changed or removed."""
    s = schema()
    with _session() as cursor:
        return _read_signature(cursor, s)


def load_library(text_model: str, image_model: str) -> tuple[tuple, list[LibraryDocument]]:
    """The signature and every SOP with its embeddings, all as they were at one moment."""
    import numpy as np

    s = schema()
    with _session() as cursor:
        cursor.execute("set transaction read only")
        cursor.arraysize = 500
        current = _read_signature(cursor, s)
        cursor.execute(f"select document_id, document_key, content_hash, file_name, folder, document_text "
                       f"from {s}.{PREFIX}_DOCUMENTS where source = :s", s=SOURCE)
        documents = {int(i): LibraryDocument(key, content_hash, file_name, folder or "", text or "")
                     for i, key, content_hash, file_name, folder, text in cursor}
        vectors: dict[int, list] = {}
        cursor.execute(f"select c.document_id, c.embedding from {s}.{PREFIX}_DOCUMENTS d join {s}.{PREFIX}_CHUNKS c "
                       "on c.document_id = d.document_id where d.source = :s and c.model_name = :m "
                       "order by c.document_id, c.chunk_no", s=SOURCE, m=text_model)
        for i, blob in cursor:
            vectors.setdefault(int(i), []).append(_vector(blob))
        cursor.execute(f"select i.document_id, i.image_hash, i.embedding from {s}.{PREFIX}_DOCUMENTS d "
                       f"join {s}.{PREFIX}_IMAGES i on i.document_id = d.document_id where d.source = :s "
                       "and i.model_name = :m order by i.document_id, i.image_no", s=SOURCE, m=image_model)
        for i, image_hash, blob in cursor:
            documents[int(i)].images.append((image_hash, _vector(blob)))
    for i, rows in vectors.items():
        documents[i].vectors = np.stack(rows)
    return current, list(documents.values())


@dataclass
class StoredRow:
    content_hash: str
    stored_as: str
    file_name: str


def stored() -> dict[str, StoredRow]:
    """SOP key -> what the tables have for it."""
    s = schema()
    with _session() as cursor:
        cursor.execute(f"select document_key, content_hash, stored_as, file_name from {s}.{PREFIX}_DOCUMENTS "
                       "where source = :s", s=SOURCE)
        return {key: StoredRow(content_hash, stored_as, file_name) for key, content_hash, stored_as, file_name in cursor}


def load_file(key: str) -> bytes | None:
    """The SOP file itself."""
    s = schema()
    with _session() as cursor:
        cursor.execute(f"select file_content from {s}.{PREFIX}_DOCUMENTS where document_key = :k and source = :s",
                       k=key, s=SOURCE)
        return next((content for content, in cursor), None)


def load_images(hashes: list[str]) -> dict[str, bytes]:
    """Image hash -> the picture itself."""
    s, found = schema(), {}
    with _session() as cursor:
        for image_hash in hashes:
            cursor.execute(f"select image_content from {s}.{PREFIX}_IMAGES where image_hash = :h and rownum = 1",
                           h=image_hash)
            for content, in cursor:
                found[image_hash] = content
    return found


INSERT_CHUNK = (f"insert into {{s}}.{PREFIX}_CHUNKS (document_id, chunk_no, chunk_text, model_name, embedding_dim, "
                "embedding) values (:1, :2, :3, :4, :5, :6)")


class _session:
    """A cursor on a new connection, with database errors turned into DatabaseError."""

    def __init__(self, commit: bool = False):
        self.commit = commit

    def __enter__(self):
        self.connection = connect()
        self.cursor = self.connection.cursor()
        return self.cursor

    def __exit__(self, kind, exc, trace):
        try:
            if kind is None and self.commit:
                self.connection.commit()
            elif kind is not None:
                self.connection.rollback()
        except Exception:
            log.warning("The database connection was lost")
        finally:
            try:
                self.connection.close()
            except Exception:
                pass
        if exc is not None and type(exc).__module__.startswith("oracledb"):
            raise DatabaseError(f"The database reported a problem ({_reason(exc)}).") from exc
        return False


def sync(documents: list[StoredDocument], keep: frozenset[str] = frozenset()) -> dict:
    """Bring the tables in line with the SOP folder: store new and changed SOPs, remove those that are gone.
    Each SOP is committed on its own, so an interrupted run continues where it stopped.
    `keep`: keys that are not removed although they are not in `documents`."""
    if not documents:  # an empty or unavailable folder must not empty the tables
        return {"stored": 0, "removed": 0, "unchanged": 0}
    import oracledb

    s, stored = schema(), 0
    with _session(commit=True) as cursor:
        cursor.execute(f"select document_key, content_hash, stored_as from {s}.{PREFIX}_DOCUMENTS where source = :s",
                       s=SOURCE)
        present = {key: (content_hash, stored_as) for key, content_hash, stored_as in cursor}
        for d in documents:
            if present.get(d.key) == (d.content_hash, d.stored_as):
                continue
            content, images = d.content(), d.images()
            cursor.execute(f"delete from {s}.{PREFIX}_DOCUMENTS where document_key = :k and source = :s", s=SOURCE, k=d.key)
            document_id = next_document_id()
            cursor.setinputsizes(content=oracledb.DB_TYPE_BLOB, text=oracledb.DB_TYPE_CLOB)
            cursor.execute(f"""insert into {s}.{PREFIX}_DOCUMENTS (document_id, source, document_key, name, file_name, folder,
                                 content_hash, stored_as, file_size, file_content, document_text)
                               values (:id, :source, :key, :name, :file_name, :folder, :hash, :stored_as, :bytes, :content,
                                 :text)""",
                           {"id": document_id, "source": SOURCE, "key": d.key, "name": d.name[:400], "file_name": d.file_name[:400],
                            "folder": d.folder[:1000], "hash": d.content_hash, "stored_as": d.stored_as,
                            "bytes": len(content), "content": content, "text": d.text})
            if d.chunks:
                cursor.setinputsizes(None, None, oracledb.DB_TYPE_CLOB, None, None, oracledb.DB_TYPE_BLOB)
                cursor.executemany(INSERT_CHUNK.format(s=s),
                                   [(document_id, n, text, d.text_model, len(vector), _blob(vector))
                                    for n, (text, vector) in enumerate(d.chunks)])
            for n, image in enumerate(images):  # one at a time: they can be large
                cursor.setinputsizes(None, None, None, None, oracledb.DB_TYPE_BLOB, None, None, oracledb.DB_TYPE_BLOB)
                cursor.execute(f"insert into {s}.{PREFIX}_IMAGES values (:1, :2, :3, :4, :5, :6, :7, :8)",
                               (document_id, n, image.name[:400], image.hash, image.content, d.image_model,
                                len(image.vector), _blob(image.vector)))
            cursor.connection.commit()
            stored += 1
        gone = set(present) - {d.key for d in documents} - keep
        for key in gone:
            cursor.execute(f"delete from {s}.{PREFIX}_DOCUMENTS where document_key = :k and source = :s", s=SOURCE, k=key)
    return {"stored": stored, "removed": len(gone), "unchanged": len(documents) - stored}


# ---- The folders to synchronise from (see sop_folders.py) ---------------------------------


@dataclass
class FolderRow:
    id: int
    path: str
    active: bool
    main: bool


@dataclass
class FolderChange:
    path: str
    action: str          # ADDED, ENABLED, DISABLED or REMOVED
    changed_at: str      # ISO, UTC


def _rows_if_table_exists(cursor, sql: str) -> list:
    try:
        cursor.execute(sql)
    except Exception as exc:
        if _reason(exc) == "ORA-00942":  # the table does not exist
            return []
        raise
    return list(cursor)


def load_folders() -> tuple[list[FolderRow], list[FolderChange]]:
    """The folders in the order they were added, and the latest changes to the list, newest first. Both are empty if
    the tables were not created yet."""
    s = schema()
    with _session() as cursor:
        rows = _rows_if_table_exists(cursor, f"select folder_id, folder_path, active_flag, main_flag "
                                             f"from {s}.{PREFIX}_SOP_FOLDERS order by folder_id")
        changes = _rows_if_table_exists(cursor, f"select folder_path, action, sys_extract_utc(change_date) "
                                                f"from {s}.{PREFIX}_SOP_FOLDER_HIST order by change_id desc "
                                                f"fetch first {SHOWN_CHANGES} rows only")
    return ([FolderRow(int(i), path, active == "Y", main == "Y") for i, path, active, main in rows],
            [FolderChange(path, action, f"{at.isoformat(timespec='seconds')}+00:00") for path, action, at in changes])


def _record_change(cursor, s: str, path: str, action: str) -> None:
    """In the same transaction as the change itself."""
    cursor.execute(f"insert into {s}.{PREFIX}_SOP_FOLDER_HIST (change_id, folder_path, action) values (:id, :path, :action)",
                   id=next_document_id(), path=path, action=action)


def add_folders(folders: list[tuple[str, bool]]) -> list[int]:
    """Add (path, whether it is the main folder), all or none. Returns their ids. Creates the tables if needed."""
    s, ids = schema(), []
    with _session(commit=True) as cursor:
        create_tables(cursor.connection)
        for path, main in folders:
            ids.append(next_document_id())
            cursor.execute(f"insert into {s}.{PREFIX}_SOP_FOLDERS (folder_id, folder_path, main_flag) "
                           "values (:id, :path, :main)", id=ids[-1], path=path, main="Y" if main else "N")
            _record_change(cursor, s, path, "ADDED")
    return ids


def _change_folder(folder_id: int, sql: str, action: str, unless_active: str | None = None) -> bool:
    s = schema()
    with _session(commit=True) as cursor:
        create_tables(cursor.connection)
        cursor.execute(f"select folder_path, active_flag from {s}.{PREFIX}_SOP_FOLDERS where folder_id = :id for update",
                       id=folder_id)
        found = next(iter(cursor), None)
        if found is None:
            return False
        path, active = found
        if active != unless_active:  # else it is as wanted already
            cursor.execute(sql.format(table=f"{s}.{PREFIX}_SOP_FOLDERS"), id=folder_id)
            _record_change(cursor, s, path, action)
        return True


def set_folder_active(folder_id: int, active: bool) -> bool:
    """False if there is no such folder."""
    flag = "Y" if active else "N"
    return _change_folder(folder_id, f"update {{table}} set active_flag = '{flag}' where folder_id = :id",
                          "ENABLED" if active else "DISABLED", unless_active=flag)


def remove_folder(folder_id: int) -> bool:
    """Takes the folder off the list. Its SOPs stay. False if there is no such folder."""
    return _change_folder(folder_id, "delete from {table} where folder_id = :id", "REMOVED")


def main() -> int:
    from pathlib import Path

    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if sys.argv[1:] != ["create"]:
        print("Usage: python -m app.sop_db create")
        return 2
    connection = connect()
    try:
        created = create_tables(connection)
    finally:
        connection.close()
    print(f"Schema {schema()}: created {', '.join(created)}" if created else f"Schema {schema()}: all tables exist already")
    return 0


if __name__ == "__main__":
    sys.exit(main())
