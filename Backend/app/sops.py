"""SOP library: find the company's own procedures for a ticket.

SOP_DIR in Backend/.env is a folder of SOP documents on this computer (subfolders included), for example a
SharePoint library synced with OneDrive. Leave it empty to turn the feature off.

- Word (.docx), PDF, PowerPoint (.pptx) and Excel (.xlsx) files are read. Everything else (zips, videos,
  CSV data files) is ignored.
- The folder is checked for changes at most every REFRESH_SECONDS.
- With SOP_DB=true, the SOPs, their pictures and all embeddings are also kept in Oracle (sop_db.py), and
  embeddings already stored there are not worked out again.
- With SOP_SOURCE=oracle, the SOPs are read from those tables. The folder is then only read when someone
  synchronises (start_sync, the page's "SOP sync" tab); nothing is carried over to the tables by itself.
  More folders can be added on that tab (sop_folders.py).
- The search runs on this computer and sends nothing anywhere. SOPs whose title shares enough words with
  the ticket come first. Semantic search (embeddings.py) then adds SOPs with a close meaning in other words.
  SOP_SEMANTIC=false turns that part off; it is also skipped when its model is not installed.
- SOP_SEND_TO_AI=true also sends the text of the few SOPs that match a ticket to the AI provider, with that
  ticket. By default it is off: the page lists the matching SOPs and the AI never sees them, names included.
"""

import hashlib
import logging
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import load_workbook
from pypdf import PdfReader

from . import embeddings, sop_db, sop_folders, sop_images, sop_schedule
from .models import SopMatch
from .sop_folders import SopFolder

log = logging.getLogger(__name__)

EXTENSIONS = (".docx", ".pdf", ".pptx", ".xlsx")
REFRESH_SECONDS = 30
RETRY_SECONDS = 300        # after the database failed while there are SOPs in memory to go on with
MAX_SOPS = 4               # per ticket
MAX_SOP_CHARS = 5_000      # of one SOP sent to the AI; most SOPs fit whole
MAX_FILE_CHARS = 200_000   # read from one file
CHUNK_CHARS = 1_500
QUERY_CHARS = 4_000
MIN_TITLE_SHARE = 0.3      # how much of an SOP's title a ticket must cover (rare words weigh more)
MIN_RELATIVE_SHARE = 0.6   # drop SOPs whose title fits much worse than the best one
# Semantic similarity, 0 to 1. Measured on real SOPs: unrelated tickets reached 0.48 at most.
MIN_SIMILARITY = 0.50
SIMILARITY_MARGIN = 0.05   # list only those about as close as the closest one
MAX_SEMANTIC = 2
PART_CHARS, PART_STEP = 700, 600  # SOP text is compared in overlapping parts (the model reads ~256 tokens)
TEXT_RECIPE = f"{embeddings.MODEL_NAME}/{PART_CHARS}/{PART_STEP}"  # stored embeddings are used only if made alike
MIN_TYPO_LENGTH = 5        # shorter words are too easily mistaken for one another
MIN_PICTURE_SIMILARITY = 0.82  # different SOP pictures are 0.75 alike on average; ordinary photos reach about 0.8
MAX_PICTURE_SOPS = 5
SNIPPET_CHARS = 160
MAX_LOOKUP_WORDS = 3       # a ticket this short is read as a search for those words
TITLE_WEIGHT = 3           # a word in the file name counts as this many in the text
ORACLE = "oracle"          # _Index.root when the SOPs come from the tables

_STOPWORDS = frozenset(
    "a about after all also am an and any are as at be been before but by can cannot could did do does for from get "
    "had has have he hello help her hi him his how i if in into is issue it its just like me my need no not of on or "
    "our out please problem regards see she should so some thank thanks that the their them then there these they "
    "this to up us use used user using was we were what when where which while who why will with would you your"
    .split())

# Words found in tickets and SOPs about anything, so sharing them says nothing about the subject.
_GENERIC = (
    "oracle fusion ebs system application app error fail failure warning export extract import print screen page open "
    "click select enter run process complete save close new create attempt receive show see attach below team request "
    "ticket work time today current file data report number name value search find change update access urgent asap "
    "check follow still unable correct incorrect wrong missing available manage management review edit work "
    "instructions running one two")


class SopsUnavailable(Exception):
    """The SOP folder can't be used; the message is shown to the user."""


@dataclass
class Sop:
    id: str
    name: str            # file name without its extension: what the AI cites
    path: Path           # when read from Oracle, only the file name
    folder: str
    chunks: list[str]
    terms: list[Counter] = field(default_factory=list)  # per chunk, title included
    topic: set[str] = field(default_factory=set)        # the title's meaningful words
    vectors: object = None  # numpy array: the title, then each part of the text; None = keywords only
    folder_id: int = 0      # which SopFolder it was read from


@dataclass
class _Index:
    root: str
    signature: tuple
    sops: list[Sop]
    unreadable: list[str]
    document_frequency: Counter
    average_length: float
    text_words: set[str] = field(default_factory=set)  # every word in the SOP texts, titles left out
    semantic_note: str | None = None  # why semantic search is not used; None when it is
    unreadable_ids: frozenset[str] = frozenset()


_lock = threading.Lock()
_index: _Index | None = None
_checked_at = 0.0
_text_cache: dict[tuple, str | None] = {}  # (path, mtime, size) -> text; None = could not be read
_vector_cache: dict[tuple, object] = {}  # same key -> vectors


@dataclass
class _Pictures:
    vectors: object                       # numpy array, one row per entry
    entries: list[tuple[Sop, str]]        # the SOP and a thumbnail, or the picture's hash if it is in Oracle
    in_database: bool = False


_pictures: _Pictures | None = None
_pictures_note: str | None = None         # why there is no picture search (yet)
_picture_cache: dict[str, tuple] = {}     # picture hash -> (vector, thumbnail)
_database: dict | None = None             # the result of the last synchronisation
_extras_lock = threading.Lock()           # one background run at a time
# Only with SOP_SOURCE=oracle:
_next_check = 0.0                         # when to look for changes in the tables
_source_note: str | None = None           # why the tables could not be read the last time
_NO_FOLDERS = {"folders": None, "folder_history": None}  # not known
_folder_view = _NO_FOLDERS                # the folders to synchronise from and their history, as last shown


def folder() -> str | None:
    return os.getenv("SOP_DIR", "").strip().strip('"') or None


def enabled() -> bool:
    return sop_db.is_source() or folder() is not None


def send_to_ai() -> bool:
    """Off unless clearly switched on, so a typo never sends internal documents out."""
    return os.getenv("SOP_SEND_TO_AI", "").strip().lower() in ("true", "1", "yes", "on")


def semantic_wanted() -> bool:
    return os.getenv("SOP_SEMANTIC", "").strip().lower() not in ("false", "0", "no", "off")


def pictures_wanted() -> bool:
    return os.getenv("SOP_IMAGES", "").strip().lower() not in ("false", "0", "no", "off")


# ---- Synonyms ---------------------------------------------------------------------------
# Every form in a group is turned into the group's short form, in tickets, searches and SOPs alike. So "PO"
# and "purchase order" are the same single word, and the "order" in it can't match "Planned Order".

SYNONYMS_FILE = Path(__file__).resolve().parents[1] / "sop_synonyms.txt"
_synonyms: dict[str, list[str]] = {}    # short form -> other forms, as written in the file
_short_form: dict[str, str] = {}        # any other form, lower case -> short form, lower case
_forms_pattern: re.Pattern | None = None
_plural_pattern: re.Pattern | None = None


def _load_synonyms() -> None:
    global _synonyms, _short_form, _forms_pattern, _plural_pattern
    try:
        lines = SYNONYMS_FILE.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:  # the file is optional
        lines = []
    groups: dict[str, list[str]] = {}
    for line in lines:
        short, equals, others = line.partition("=")
        short = short.strip()
        forms = [re.sub(r"\s+", " ", f).strip() for f in others.split(",")]
        if equals and not line.lstrip().startswith("#") and re.fullmatch(r"[A-Za-z0-9]{2,}", short):
            groups.setdefault(short, []).extend(f for f in forms if f)
    _synonyms = groups
    _short_form = {f.lower(): short.lower() for short, forms in groups.items() for f in forms}
    # Longest first: "purchase requisition" must win over "purchase".
    longest_first = sorted(_short_form, key=len, reverse=True)
    _forms_pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(f).replace(r"\ ", r"\s+") for f in longest_first)
                                + r")(?!\w)", re.IGNORECASE) if longest_first else None
    # "POs" is more than one PO, but "POS" and "pos" are point of sale, so this one looks at the case.
    _plural_pattern = re.compile(r"\b(" + "|".join(map(re.escape, groups)) + r")s\b") if groups else None


def _unify(text: str) -> str:
    if _plural_pattern:
        text = _plural_pattern.sub(r"\1", text)
    if _forms_pattern:
        text = _forms_pattern.sub(lambda m: _short_form[re.sub(r"\s+", " ", m.group()).lower()], text)
    return text


# ---- Reading files ---------------------------------------------------------------------


def _local(tag) -> str:
    """An XML tag without its namespace: Word's two .docx variants use different namespaces."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _paragraphs(root: ET.Element) -> list[str]:
    """The text of each paragraph in document order. Text boxes are stored twice (the second copy, in
    "Fallback", is for old versions of Office), so that copy is skipped."""
    lines: list[str] = []

    def walk(node: ET.Element, current: list[str]) -> None:
        for child in node:
            name = _local(child.tag)
            if name == "Fallback":
                continue
            if name == "p":
                own: list[str] = []
                walk(child, own)
                lines.append("".join(own))
            elif name == "t":
                current.append(child.text or "")
            elif name in ("tab", "br", "cr"):
                current.append(" ")
            else:
                walk(child, current)

    walk(root, [])
    return lines


def _read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        return "\n".join(_paragraphs(ET.fromstring(z.read("word/document.xml"))))


def _read_pptx(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        slides = [(int(m.group(1)), n) for n in z.namelist() if (m := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", n))]
        return "\n".join(line for _, name in sorted(slides) for line in _paragraphs(ET.fromstring(z.read(name))))


def _read_pdf(path: Path) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)


def _read_xlsx(path: Path) -> str:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        lines, size = [], 0
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                line = " | ".join(str(v) for v in row if v is not None)
                lines.append(line)
                size += len(line)
                if size > MAX_FILE_CHARS:
                    return "\n".join(lines)
        return "\n".join(lines)
    finally:
        wb.close()


_READERS = {".docx": _read_docx, ".pptx": _read_pptx, ".pdf": _read_pdf, ".xlsx": _read_xlsx}


def _read(path: Path) -> str | None:
    """The file's text, or None if it is damaged, protected, or has no text (such as a scanned PDF)."""
    try:
        text = _READERS[path.suffix.lower()](path)
    except Exception:  # the readers raise many different errors; one bad file must not stop the rest
        return None
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_FILE_CHARS] or None


def _chunk(text: str) -> list[str]:
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > CHUNK_CHARS:  # one very long paragraph
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:CHUNK_CHARS])
            line = line[CHUNK_CHARS:]
        if current and len(current) + len(line) + 1 > CHUNK_CHARS:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    return chunks + ([current] if current else [])


# ---- Index -----------------------------------------------------------------------------


def _stem(word: str) -> str:
    """Enough to match upload/uploads/uploading and history/histories."""
    if word.isdigit():
        return word
    for suffix, replacement in (("ies", "y"), ("ing", ""), ("ed", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[:-len(suffix)] + replacement
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _terms(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", _unify(text).lower()) if len(w) > 1 and w not in _STOPWORDS]


_GENERIC_TERMS = frozenset(_terms(_GENERIC))


def _topic(text: str) -> set[str]:
    """The words that say what a text is about: no generic words, no numbers."""
    return {t for t in _terms(text) if t not in _GENERIC_TERMS and not t.isdigit()}


def _scan(root: Path) -> list[tuple[Path, int, int]]:
    found = []
    for directory, _, names in os.walk(root):
        for name in names:
            # "~$..." is Office's lock file for a document that is open
            if name.lower().endswith(EXTENSIONS) and not name.startswith("~$"):
                path = Path(directory, name)
                try:
                    info = path.stat()
                except OSError:  # removed while scanning
                    continue
                found.append((path, info.st_mtime_ns, info.st_size))
    return sorted(found)


def _plain_title(sop: Sop) -> str:
    title = re.sub(r"^\d+\s+", "", sop.path.stem).replace("_", " ")
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", title)  # "ImportExport" is two words


def _content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parts(sop: Sop) -> list[str]:
    """What is embedded for an SOP: its title, then overlapping parts of its text."""
    title, text = _plain_title(sop), "\n".join(sop.chunks)
    return [title] + [f"{title}\n{text[i:i + PART_CHARS]}" for i in range(0, len(text), PART_STEP)]


def _stored_vectors(wanted: list[tuple[tuple, Sop]]) -> dict:
    """Embeddings the database already has for these files."""
    if not wanted or not sop_db.enabled():
        return {}
    try:
        stored = sop_db.load_text_vectors(TEXT_RECIPE)
        found = {key: stored.get((sop.id, _content_hash(sop.path))) for key, sop in wanted}
        return {key: found[key] for key, sop in wanted
                if found[key] is not None and len(found[key]) == len(_parts(sop))}
    except Exception as exc:  # work them out here instead
        log.warning("SOP embeddings were not read from the database: %s", exc)
        return {}


def _add_vectors(sops: list[tuple[tuple, Sop]]) -> str | None:
    """Fill in Sop.vectors, computing them only for new and changed files. Returns why not, if it can't."""
    global _vector_cache
    if not semantic_wanted():
        return "Semantic search is switched off (SOP_SEMANTIC)."
    vectors = {key: _vector_cache[key] for key, _ in sops if key in _vector_cache}
    vectors |= _stored_vectors([(key, sop) for key, sop in sops if key not in vectors])
    try:
        for key, sop in sops:
            if key not in vectors:
                vectors[key] = embeddings.embed(_parts(sop))
    except embeddings.Unavailable as exc:
        return str(exc)
    except Exception:  # semantic search is a bonus: the keyword search must keep working
        log.exception("Semantic search failed while reading the SOPs")
        return "Semantic search failed; see the backend's log."
    _vector_cache = vectors
    for key, sop in sops:
        sop.vectors = vectors[key]
    return None


Scans = list[tuple[SopFolder, list[tuple[Path, int, int]]]]  # folders with their files


def _read_folders(scans: Scans) -> tuple[list[tuple], list[Sop], dict[str, str]]:
    """The cache keys and SOPs (without vectors), and the files that can't be read (id -> shown name)."""
    global _text_cache
    _text_cache = {key: _text_cache[key] if key in _text_cache else _read(key[0]) for _, files in scans for key in files}

    sops, keys, unreadable, seen = [], [], {}, set()
    # Of identical files, the one in the folder that was added first is kept, so that a new folder doesn't replace SOPs.
    for source, files in scans:
        # Shortest name first, so that of two identical files "X" is kept rather than "X - Copy".
        for key in sorted(files, key=lambda f: (len(f[0].name), str(f[0]))):
            path, text = key[0], _text_cache[key]
            relative = path.relative_to(source.path)
            if text is None:
                unreadable[source.sop_id(relative)] = source.shown(relative)
                continue
            if text in seen:
                continue
            seen.add(text)
            keys.append(key)
            sops.append(Sop(id=source.sop_id(relative), name=path.stem, path=path, folder=source.shown(relative.parent),
                            chunks=_chunk(text), folder_id=source.id))
    return keys, sops, unreadable


def _build(root: str, scans: Scans) -> _Index:
    keys, sops, unreadable = _read_folders(scans)
    index = _finish(root, tuple(key for _, files in scans for key in files), sops, sorted(unreadable.values()),
                    _add_vectors(list(zip(keys, sops))))
    index.unreadable_ids = frozenset(unreadable)
    return index


def _finish(root: str, signature: tuple, sops: list[Sop], unreadable: list[str], semantic_note: str | None) -> _Index:
    repeated = {n for n, count in Counter(s.name.casefold() for s in sops).items() if count > 1}
    for sop in sops:
        title = _terms(sop.name) * TITLE_WEIGHT
        sop.topic = _topic(_plain_title(sop))
        sop.terms = [Counter(title + _terms(chunk)) for chunk in sop.chunks]
        if sop.name.casefold() in repeated:  # different files with the same name must be citable apart
            sop.name = f"{sop.name} ({sop.folder or 'main folder'}, {sop.path.suffix[1:]})"

    all_terms = [t for s in sops for t in s.terms]
    frequency = Counter(term for t in all_terms for term in t)
    average = sum(sum(t.values()) for t in all_terms) / len(all_terms) if all_terms else 1.0
    return _Index(root, signature, sops, unreadable, frequency, average,
                  {t for s in sops for chunk in s.chunks for t in _terms(chunk)}, semantic_note)


def _start_extras(index: _Index) -> None:
    """Pictures and the database take a while, so they are done in the background."""
    global _pictures_note
    if pictures_wanted() or sop_db.enabled():
        _pictures_note = "The pictures in the SOPs are still being read. Try again in a minute."
        threading.Thread(target=_run_extras, args=(index,), name="sop-extras", daemon=True).start()


def _run_extras(index: _Index) -> None:
    global _database, _pictures_note
    with _extras_lock:
        if index is not _index:  # the folder changed again while this run was waiting
            return
        try:
            pictures = _read_pictures(index)
        except Exception:
            log.exception("The pictures in the SOPs could not be read")
            pictures, _pictures_note = None, "The picture search failed; see the backend's log."
        if sop_db.enabled():
            _database = {"state": "running"}
            try:
                cache = _picture_cache
                _database = {"state": "ready", **_store(index, pictures is not None, lambda sop: [
                    sop_db.StoredImage(p.name, p.hash, p.content, cache[p.hash][0])
                    for p in (pictures or {}).get(sop.id, [])])}
            except sop_db.DatabaseError as exc:
                log.warning("SOPs were not stored in the database: %s", exc)
                _database = {"state": "failed", "reason": str(exc)}
            except Exception:
                log.exception("SOPs were not stored in the database")
                _database = {"state": "failed", "reason": "Storing the SOPs failed; see the backend's log."}


def _read_pictures(index: _Index) -> dict[str, list] | None:
    """SOP id -> its pictures. Makes the picture search ready. None when it isn't used."""
    global _pictures, _pictures_note, _picture_cache
    if not pictures_wanted():
        _pictures, _pictures_note = None, "The picture search is switched off (SOP_IMAGES)."
        return None
    found = {sop.id: sop_images.extract(sop.path) for sop in index.sops}
    contents = {p.hash: p.content for pictures in found.values() for p in pictures}
    missing = [h for h in contents if h not in _picture_cache]
    stored = {}
    if missing and sop_db.enabled():
        try:
            stored = sop_db.load_image_vectors(sop_images.MODEL_NAME)
        except Exception as exc:
            log.warning("Picture embeddings were not read from the database: %s", exc)
    cache = {h: _picture_cache[h] for h in contents if h in _picture_cache}
    try:
        for h in missing:
            vector = stored[h] if h in stored else sop_images.embed([contents[h]])[0]
            cache[h] = (vector, sop_images.thumbnail(contents[h]))
    except embeddings.Unavailable as exc:
        _pictures, _pictures_note = None, str(exc)
        return None
    import numpy as np

    entries = [(sop, cache[p.hash]) for sop in index.sops for p in found[sop.id]]
    _picture_cache = cache
    _pictures = _Pictures(np.stack([vector for _, (vector, _) in entries]) if entries else None,
                          [(sop, thumbnail) for sop, (_, thumbnail) in entries])
    _pictures_note = None
    return found


def _recipe(with_pictures: bool) -> str:
    return f"{TEXT_RECIPE};{sop_images.MODEL_NAME if with_pictures else 'no pictures'}"


def _store(index: _Index, with_pictures: bool, images, keep: frozenset[str] = frozenset()) -> dict:
    """Bring the tables in line with the folder. `images`: function from an SOP to its StoredImages. `keep`: ids
    that stay in the tables although they are not in the folder."""
    if index.semantic_note is not None:
        raise sop_db.DatabaseError(f"There are no embeddings to store. {index.semantic_note}")
    recipe = _recipe(with_pictures)
    # A file that is there but can't be read now, such as one that is locked, keeps its stored copy.
    keep |= index.unreadable_ids
    return sop_db.sync([sop_db.StoredDocument(
        key=sop.id, name=sop.name, file_name=sop.path.name, folder=sop.folder, content_hash=_content_hash(sop.path),
        content=sop.path.read_bytes, text="\n".join(sop.chunks), chunks=list(zip(_parts(sop), sop.vectors)),
        images=lambda sop=sop: images(sop), stored_as=recipe, text_model=TEXT_RECIPE,
        image_model=sop_images.MODEL_NAME) for sop in index.sops], keep)


# ---- Reading the SOPs from Oracle (SOP_SOURCE=oracle) ------------------------------------


def _build_from_database() -> tuple[_Index, _Pictures | None, str | None]:
    """The index, the pictures and why there is no picture search."""
    signature, documents = sop_db.load_library(TEXT_RECIPE, sop_images.MODEL_NAME)
    documents.sort(key=lambda d: (len(d.file_name), d.folder, d.file_name))
    sops = [Sop(id=d.key, name=Path(d.file_name).stem, path=Path(d.file_name), folder=d.folder,
                chunks=_chunk(d.text) or [""]) for d in documents]
    note = None if semantic_wanted() else "Semantic search is switched off (SOP_SEMANTIC)."
    if note is None:
        try:
            for d, sop in zip(documents, sops):
                parts = _parts(sop)
                fits = d.vectors is not None and len(d.vectors) == len(parts)
                sop.vectors = d.vectors if fits else embeddings.embed(parts)
        except embeddings.Unavailable as exc:
            note = str(exc)
        except Exception:
            log.exception("Semantic search failed while reading the SOPs from Oracle")
            note = "Semantic search failed; see the backend's log."
    index = _finish(ORACLE, signature, sops, [], note)
    if not pictures_wanted():
        return index, None, "The picture search is switched off (SOP_IMAGES)."
    images = [(sop, image_hash, vector) for d, sop in zip(documents, sops) for image_hash, vector in d.images]
    if not images:
        return index, None, None
    import numpy as np

    return index, _Pictures(np.stack([v for _, _, v in images]), [(s, h) for s, h, _ in images], in_database=True), None


def _current_from_database() -> _Index:
    global _index, _next_check, _source_note, _pictures, _pictures_note
    with _lock:
        loaded = _index if _index is not None and _index.root == ORACLE else None
        if time.monotonic() < _next_check:
            if loaded is None:
                raise SopsUnavailable(_source_note)
            return loaded
        try:
            synonyms_before = _synonyms
            _load_synonyms()
            if loaded is None or _synonyms != synonyms_before or loaded.signature != sop_db.signature():
                loaded, _pictures, _pictures_note = _build_from_database()
                _index = loaded
        except sop_db.DatabaseError as exc:
            log.warning("The SOPs were not read from the database: %s", exc)
            _source_note = f"The SOPs could not be read from Oracle. {exc}"
            _next_check = time.monotonic() + (REFRESH_SECONDS if loaded is None else RETRY_SECONDS)
            if loaded is None:
                raise SopsUnavailable(_source_note) from exc
            return loaded  # go on with what was read before
        _source_note, _next_check = None, time.monotonic() + REFRESH_SECONDS
    return loaded


# ---- Synchronising the folders to Oracle, when someone asks for it ------------------------


def _check_sync_settings() -> None:
    """Raises SopsUnavailable with the reason if synchronising is not possible."""
    if not sop_db.is_source():
        raise SopsUnavailable("The app reads the SOPs from the folder, so there is nothing to synchronise by hand. "
                              "Set SOP_SOURCE=oracle in Backend/.env to use this.")
    if not sop_db.enabled():
        raise SopsUnavailable("Saving SOPs in Oracle is switched off. Set SOP_DB=true in Backend/.env.")


def _sync_folders() -> tuple[list[SopFolder], list[SopFolder]]:
    """The folders to synchronise from: those that are there, and those that can't be reached now, such as a network
    folder that is offline. Raises SopsUnavailable if there is none to read."""
    global _folder_view
    folders, changes = sop_folders.listed(folder())
    found = [f for f in folders if f.active and f.path.is_dir()]
    absent = [f for f in folders if f.active and f not in found]
    _folder_view = {
        "folders": [{"id": f.id, "path": str(f.path), "active": f.active, "found": f in found if f.active else None}
                    for f in folders],
        "folder_history": [{"path": c.path, "action": c.action, "changed_at": c.changed_at} for c in changes]}
    if not folders:
        raise SopsUnavailable("There is no SOP folder in the list. Add one under Folders.")
    if not found and not absent:
        raise SopsUnavailable("All SOP folders are disabled. Enable one under Folders.")
    if not found:
        raise SopsUnavailable(f"SOP folder not found: {_paths(absent)}. Check the path, and that the drive or share is connected.")
    return found, absent


def _paths(folders: list[SopFolder]) -> str:
    return ", ".join(str(f.path) for f in folders)


def add_folder(path: str) -> None:
    """Raises ValueError if the path can't be used. Blocking, like the next two."""
    _check_sync_settings()
    sop_folders.add(path, folder())


def set_folder_active(folder_id: int, active: bool) -> bool:
    _check_sync_settings()
    return sop_db.set_folder_active(sop_folders.stored_id(folder_id, folder()), active)


def remove_folder(folder_id: int) -> bool:
    _check_sync_settings()
    return sop_db.remove_folder(sop_folders.stored_id(folder_id, folder()))


def _moved(stored: dict, hashes: dict[str, str]) -> set[str]:
    """Stored SOPs whose very same file is now elsewhere in the folder, or has another name."""
    present = set(hashes.values())
    return {key for key, row in stored.items() if key not in hashes and row.content_hash in present}


def _compare(found: list[SopFolder], absent: list[SopFolder]) -> dict:
    """What synchronising would do. Changes nothing. While a folder is absent, nothing is missing or moved: the files
    may well be there."""
    _, sops, unreadable = _read_folders([(f, _scan(f.path)) for f in found])
    if not sops:
        raise SopsUnavailable("The SOP folders have no SOPs that can be read, so there is nothing to synchronise.")
    stored, recipe = sop_db.stored(), _recipe(pictures_wanted())
    hashes = {sop.id: _content_hash(sop.path) for sop in sops}
    moved = _moved(stored, hashes)
    moved_hashes = {stored[key].content_hash for key in moved}
    out = {"new": [], "changed": [], "moved": [], "missing": [], "unreadable": sorted(unreadable.values()), "unchanged": 0}
    for sop in sorted(sops, key=lambda s: s.path.name.casefold()):
        row = stored.get(sop.id)
        if row is None:
            kind = "moved" if hashes[sop.id] in moved_hashes else "new"
            if kind == "moved" and absent:  # already stored, maybe from the absent folder
                out["unchanged"] += 1
                continue
        elif (row.content_hash, row.stored_as) != (hashes[sop.id], recipe):
            kind = "changed"
        else:
            out["unchanged"] += 1
            continue
        out[kind].append({"id": sop.id, "file_name": sop.path.name, "folder_id": sop.folder_id})
    if absent:
        return out
    skip = hashes.keys() | moved | unreadable.keys()
    out["missing"] = sorted(({"id": key, "file_name": row.file_name} for key, row in stored.items() if key not in skip),
                            key=lambda m: m["file_name"].casefold())
    return out


def sync_status() -> dict:
    """The state of the synchronisation and, when none is running, what the next one would do. Blocking."""
    out = {"available": True, "reason": None, **_NO_FOLDERS, "running": False, "last": _database, "changes": None,
           **sop_schedule.overview()}
    try:
        _check_sync_settings()
        if (_database or {}).get("state") == "running":
            return {**out, **_folder_view, "running": True}
        try:
            found, absent = _sync_folders()
        except SopsUnavailable:
            out |= _folder_view  # shown also then, to put it right
            raise
        out |= _folder_view
        with _extras_lock:
            changes = _compare(found, absent)
        return {**out, "last": _database, "changes": changes}
    except SopsUnavailable as exc:
        return {**out, "available": False, "reason": str(exc)}
    except (sop_db.DatabaseError, OSError) as exc:
        reason = str(exc) if isinstance(exc, sop_db.DatabaseError) else "The SOP folders could not be read."
        return {**out, "available": False, "reason": reason}


def start_sync(remove: list[str] | None = None, trigger: str = "manual", selected: list[int] | None = None) -> bool:
    """Save the folders' new and changed SOPs in Oracle, in the background. SOPs that are no longer in a folder
    are removed only if their id is in `remove`. False if a run is busy.
    `trigger` (manual or schedule) is for the history. `selected`: ids of the folders to save from, None for all;
    what is stored from the other folders stays as it is. Blocking."""
    global _database
    _check_sync_settings()
    try:
        folders = _sync_folders()
    except sop_db.DatabaseError:
        folders = None  # the run tries again, and puts the reason in the history
    if folders and selected is not None and not {f.id for f in folders[0]}.issuperset(selected):
        raise SopsUnavailable("The list of folders has changed. Check the ticked folders and try again.")
    if (_database or {}).get("state") == "running" or not _extras_lock.acquire(timeout=30):
        return False
    _database = {"state": "running"}
    threading.Thread(target=_run_sync, args=(folders, set(remove or []), trigger, selected), name="sop-sync", daemon=True).start()
    return True


def _run_sync(folders: tuple[list[SopFolder], list[SopFolder]] | None, remove: set[str], trigger: str,
              selected: list[int] | None) -> None:
    """The caller has taken _extras_lock."""
    global _database, _next_check

    def images(sop: Sop) -> list[sop_db.StoredImage]:  # called only for SOPs that must be stored
        return [sop_db.StoredImage(p.name, p.hash, p.content, sop_images.embed([p.content])[0])
                for p in (sop_images.extract(sop.path) if pictures_wanted() else [])]

    def now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    started_at = now()
    result = {"state": "failed", "reason": "The synchronisation failed; see the backend's log."}
    files: dict[str, list[str]] = {}
    try:
        found, absent = folders or _sync_folders()
        # All folders are read, also when only some are selected: what is gone or moved shows only from all of them.
        keys, sops, unreadable = _read_folders([(f, _scan(f.path)) for f in found])
        stored = sop_db.stored()
        hashes = {sop.id: _content_hash(sop.path) for sop in sops}
        moved = _moved(stored, hashes)
        present = hashes.keys() | unreadable.keys()
        remove = remove - present
        wanted = list(zip(keys, sops))
        if absent:  # as in _compare: remove nothing, and don't store a second copy of a file from the absent folder
            elsewhere = {stored[key].content_hash for key in moved}
            wanted = [(k, s) for k, s in wanted if s.id in stored or hashes[s.id] not in elsewhere]
            remove, moved = set(), set()
        if selected is not None:  # leave out what is new or changed in the other folders
            recipe = _recipe(pictures_wanted())
            wanted = [(k, s) for k, s in wanted if s.folder_id in selected or (
                s.id in stored and (stored[s.id].content_hash, stored[s.id].stored_as) == (hashes[s.id], recipe))]
            saved = {hashes[s.id] for _, s in wanted}
            moved = {key for key in moved if stored[key].content_hash in saved}
        index = _finish("", (), [s for _, s in wanted], [], _add_vectors(wanted))
        index.unreadable_ids = frozenset(unreadable)
        result = {"state": "ready", **_store(index, pictures_wanted(), images, frozenset(stored) - remove - moved)}
        same = {key for key, row in stored.items() if (row.content_hash, row.stored_as) == (hashes.get(key), _recipe(pictures_wanted()))}
        if absent:
            result["reason"] = f"Not reached, so nothing was removed: {_paths(absent)}"
        if selected is not None:
            result["folders"] = [str(f.path) for f in found if f.id in selected]
        files = {"saved_files": sorted(sop.path.name for sop in index.sops if sop.id not in same)[:sop_schedule.MAX_NAMES],
                 "removed_files": sorted(row.file_name for key, row in stored.items() if index.sops and key in remove | moved
                                         and key not in present)[:sop_schedule.MAX_NAMES]}
    except (sop_db.DatabaseError, embeddings.Unavailable, SopsUnavailable) as exc:
        log.warning("The SOP folders were not synchronised: %s", exc)
        result["reason"] = str(exc)
    except Exception:
        log.exception("The SOP folders were not synchronised")
    finally:
        _next_check = 0.0  # also after a failure: some SOPs may have been stored
        finished_at = now()
        sop_schedule.record({"started_at": started_at, "finished_at": finished_at, "trigger": trigger, **result, **files})
        _database = {**result, "finished_at": finished_at}
        _extras_lock.release()


def _add_thumbnails(matches: list[dict]) -> None:
    """Turn the hashes into pictures. Without them the matches are still useful."""
    try:
        contents = sop_db.load_images([m["thumbnail"] for m in matches])
    except sop_db.DatabaseError as exc:
        log.warning("The pictures were not read from the database: %s", exc)
        contents = {}
    for m in matches:
        content = contents.get(m["thumbnail"])
        m["thumbnail"] = sop_images.thumbnail(content) if content else ""


def similar_pictures(content: bytes) -> dict:
    """The SOPs with a picture most like this one, closest first. Blocking. Raises ValueError if it isn't a picture."""
    _current()
    pictures, note = _pictures, _pictures_note
    if pictures is None or pictures.vectors is None:
        return {"matches": [], "note": note or "The SOPs have no pictures."}
    try:
        scores = pictures.vectors @ sop_images.embed([content])[0]
    except embeddings.Unavailable as exc:
        return {"matches": [], "note": str(exc)}
    matches, seen = [], set()
    for i in (-scores).argsort():
        sop, thumbnail = pictures.entries[i]
        if scores[i] < MIN_PICTURE_SIMILARITY or len(matches) == MAX_PICTURE_SOPS:
            break
        if sop.id not in seen:
            seen.add(sop.id)
            matches.append({"id": sop.id, "name": sop.name, "folder": sop.folder, "thumbnail": thumbnail,
                            "similarity": round(float(scores[i]), 2)})
    if pictures.in_database and matches:
        _add_thumbnails(matches)
    return {"matches": matches, "note": None}


def _current() -> _Index:
    """The index, rebuilt when files were added, changed or removed. Blocking: call it from a thread."""
    global _index, _checked_at
    if sop_db.is_source():
        return _current_from_database()
    configured = folder()
    if not configured:
        raise SopsUnavailable("The SOP library is switched off (SOP_DIR is empty).")
    root = Path(configured)
    with _lock:
        fresh = _index is not None and _index.root == str(root) and time.monotonic() - _checked_at < REFRESH_SECONDS
        if not fresh:
            if not root.is_dir():
                raise SopsUnavailable("The SOP folder was not found. Check SOP_DIR in Backend/.env.")
            files = _scan(root)
            synonyms_before = _synonyms
            _load_synonyms()
            if (_index is None or _index.root != str(root) or _index.signature != tuple(files)
                    or _synonyms != synonyms_before):
                _index = _build(str(root), [(SopFolder(root), files)])
                _start_extras(_index)
            _checked_at = time.monotonic()
        return _index


def status() -> dict:
    source = "oracle" if sop_db.is_source() else "folder"
    try:
        index = _current()
    except SopsUnavailable as exc:
        return {"available": False, "sops": None, "unreadable": [], "sent_to_ai": False, "semantic": False,
                "semantic_note": None, "pictures": None, "pictures_note": None, "database": None,
                "source": source, "source_note": None, "reason": str(exc)}
    return {"available": True, "sops": len(index.sops), "unreadable": index.unreadable,
            "sent_to_ai": send_to_ai(), "semantic": index.semantic_note is None,
            "semantic_note": index.semantic_note, "pictures": len(_pictures.entries) if _pictures else None,
            "pictures_note": _pictures_note, "database": _database, "source": source,
            "source_note": _source_note, "reason": None}


def download(sop_id: str) -> tuple[str, bytes] | None:
    """File name and content. Only SOPs in the index can be downloaded; the id is never used as a path. Blocking."""
    sop = next((s for s in _current().sops if s.id == sop_id), None)
    if sop is None:
        return None
    try:
        content = sop_db.load_file(sop.id) if sop_db.is_source() else sop.path.read_bytes()
    except sop_db.DatabaseError as exc:
        raise SopsUnavailable(f"The file could not be read from Oracle. {exc}") from exc
    except OSError:  # removed or locked since the folder was read
        return None
    return None if content is None else (sop.path.name, content)


# ---- Search ----------------------------------------------------------------------------


def _idf(term: str, index: _Index, total: int) -> float:
    df = index.document_frequency[term]
    return math.log(1 + (total - df + 0.5) / (df + 0.5))


def _one_typo(a: str, b: str) -> bool:
    """Whether two different words are one slip apart: a letter added, left out or changed, or two
    neighbouring letters swapped. The first letter must be right; it rarely is the wrong one. A changed
    letter counts only in long words, as short ones become other words ("stuck" and "stock")."""
    if a == b or a[:1] != b[:1] or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), len(a))
    if len(a) < len(b):
        return a[i:] == b[i + 1:]
    return (len(a) >= 7 and a[i + 1:] == b[i + 1:]) or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])


def _with_corrections(words: set[str], index: _Index) -> set[str]:
    """The words plus the title words they are probably a misspelling of (or that are misspelled in the
    file name). If both words occur in the SOP texts, both are real words and nothing is corrected."""
    titles = {t for s in index.sops for t in s.topic if len(t) >= MIN_TYPO_LENGTH}
    return words | {t for t in titles - words for w in words
                    if len(w) >= MIN_TYPO_LENGTH and not (w in index.text_words and t in index.text_words)
                    and _one_typo(w, t)}


def _names_title(sop: Sop, subject: str) -> bool:
    """Whether the ticket's subject contains the SOP's title word for word (without its leading number).
    Needed for titles made only of common words, such as "What if", which have no topic words. In those,
    two swapped letters are forgiven ("Waht if") as long as another word is right."""
    title, said = (re.findall(r"[a-z0-9]+", text.lower()) for text in (_plain_title(sop), subject))
    if len(title) < 2:
        return bool(title) and title == said

    def same(a: str, b: str) -> bool:
        return a == b or (not sop.topic and len(a) == len(b) >= 4 and sorted(a) == sorted(b) and _one_typo(a, b))

    windows = (said[i:i + len(title)] for i in range(len(said) - len(title) + 1))
    return any(all(map(same, w, title)) and any(a == b for a, b in zip(w, title)) for w in windows)


def _title_share(sop: Sop, words: set[str], subject: set[str], index: _Index, total: int) -> float:
    """How much of the SOP's title the ticket covers, 0 to 1. One shared word is usually chance ("plan",
    "PO"), so it counts only if it is the whole title and is in the ticket's subject."""
    shared = sop.topic & words
    if len(shared) < 2 and not (shared and shared == sop.topic and shared <= subject):
        return 0.0
    return sum(_idf(t, index, total) for t in shared) / sum(_idf(t, index, total) for t in sop.topic)


def _score(terms: Counter, query: set[str], index: _Index, total: int) -> float:
    """BM25: rare words count more, and long texts don't win just by being long."""
    length = sum(terms.values())
    score = 0.0
    for term in query:
        count = terms.get(term, 0)
        if count:
            score += _idf(term, index, total) * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * length / index.average_length))
    return score


def _excerpt(sop: Sop, scores: list[float]) -> str:
    """The whole SOP if it fits, otherwise its best parts in their original order."""
    whole = "\n".join(sop.chunks)
    if len(whole) <= MAX_SOP_CHARS:
        return whole
    best = sorted(range(len(sop.chunks)), key=lambda i: (-scores[i], i))[:MAX_SOP_CHARS // CHUNK_CHARS]
    return "\n[...]\n".join(sop.chunks[i] for i in sorted(best))


def _similar(query: str, index: _Index, skip: set[str]) -> list[Sop]:
    """SOPs with a meaning close to the ticket's, closest first, without those in `skip` (ids)."""
    if index.semantic_note is not None or not index.sops or not query:
        return []
    try:
        vector = embeddings.embed([query])[0]
        close = [(float((s.vectors @ vector).max()), s) for s in index.sops]
    except Exception:
        log.exception("Semantic search failed")
        return []
    best = max(similarity for similarity, _ in close)
    close = [(c, s) for c, s in close if c >= max(MIN_SIMILARITY, best - SIMILARITY_MARGIN) and s.id not in skip]
    return [s for _, s in sorted(close, key=lambda c: (-c[0], c[1].name))[:MAX_SEMANTIC]]


def _look_up(query: str, index: _Index, total: int) -> list[Sop]:
    """For a ticket of only a word or two, such as "purchase": the SOPs that have all its words, in the title
    or the text. Longer tickets share words with many SOPs by chance, so they are not searched this way."""
    words = set(_terms(query))
    if len(re.findall(r"\w+", query)) > MAX_LOOKUP_WORDS or not _topic(query):
        return []
    found = [(not words & set(_terms(_plain_title(s))), -max(_score(t, words, index, total) for t in s.terms), s.name, s)
             for s in index.sops if words <= set().union(*s.terms)]
    return [f[-1] for f in sorted(found, key=lambda f: f[:3])]


def find(query: str, always: list[str] | None = None) -> list[SopMatch]:
    """The SOPs about the ticket's subject, best first. The first line of `query` is the ticket's subject.

    An SOP is listed if the ticket covers enough of its title (file name), or if its title or text is close
    in meaning. A ticket of only a word or two is looked up in the texts as well. Otherwise, words shared with the text alone don't count: SOPs mention many systems and fields in
    passing, which gave mostly wrong matches. `always`: names to include whatever their score (the SOPs a
    solution already cites, so that the chat can explain them). Blocking."""
    index = _current()
    query = query[:QUERY_CHARS].strip()
    subject_line = query.split("\n", 1)[0]
    words, subject = (_with_corrections(_topic(text), index) for text in (query, subject_line))
    pinned = {n.casefold() for n in always or []}
    total = sum(len(s.chunks) for s in index.sops)
    ranked = []
    for sop in index.sops:
        scores = [_score(t, words, index, total) for t in sop.terms]
        share = 1.0 if _names_title(sop, subject_line) else _title_share(sop, words, subject, index, total)
        is_pinned = sop.name.casefold() in pinned
        if is_pinned or share >= MIN_TITLE_SHARE:
            ranked.append((is_pinned, max(scores), sop, scores, share))
    ranked.sort(key=lambda r: (not r[0], -r[1], r[2].name))
    best = max((r[4] for r in ranked), default=0.0)
    listed = [s for is_pinned, _, s, _, share in ranked if is_pinned or share >= best * MIN_RELATIVE_SHARE]
    if not listed:
        listed = _look_up(query, index, total)
    listed += _similar(query, index, {s.id for s in listed})
    return [SopMatch(id=s.id, name=s.name, file_name=s.path.name, folder=s.folder,
                     text=_excerpt(s, [_score(t, words, index, total) for t in s.terms]))
            for s in listed[:MAX_SOPS]]


def read(sop_id: str) -> dict | None:
    """One SOP with its text, for the library page. Blocking."""
    sop = next((s for s in _current().sops if s.id == sop_id), None)
    return sop and {"id": sop.id, "name": sop.name, "file_name": sop.path.name, "folder": sop.folder,
                    "text": "\n".join(sop.chunks)}


def _matches(word: str, terms, typing: str | None) -> set[str]:
    """The terms a searched word stands for: itself or, for the word still being typed, its continuations."""
    if word == typing and len(word) >= 3:
        return {t for t in terms if t.startswith(word)}
    return {word} & terms.keys()


def browse(query: str) -> dict:
    """All SOPs, or those matching a search, best first, for the library page. Unlike find(), which must not
    bother people with SOPs that don't fit a ticket, this also looks for the words in the SOP texts. Blocking."""
    index = _current()
    query = " ".join(query.split())[:300]
    by_name = sorted(index.sops, key=lambda s: (s.folder.casefold(), s.name.casefold()))
    listed: list[tuple[Sop, set[str]]] = [(s, set()) for s in by_name]
    if query:
        ordered = _terms(query)
        words = _with_corrections(set(ordered), index) if ordered else set()
        # A misspelled word and its correction count as one searched word.
        groups = [{w} | {c for c in words if _one_typo(w, c)} for w in dict.fromkeys(ordered)]
        # A short form such as "POS" is complete; it must not find "Post" and "possible".
        typing = ordered[-1] if ordered and ordered[-1] not in {s.lower() for s in _synonyms} else None
        # Whole words of the name only: "PO" is not in "ImportExport".
        in_name_pattern = re.compile(rf"(?<!\w){re.escape(query)}(?!\w)", re.IGNORECASE)
        total = sum(len(s.chunks) for s in index.sops)
        ranked = []
        for sop in by_name:
            everything = sum(sop.terms, Counter())
            hits = [set().union(*(_matches(w, everything, typing) for w in g)) for g in groups]
            matched = sum(map(bool, hits))
            in_name = bool(in_name_pattern.search(_plain_title(sop)))
            if in_name or (matched and matched * 2 >= len(groups)):
                terms = set().union(*hits) if hits else set()
                score = max(_score(t, terms, index, total) for t in sop.terms)
                in_title = bool(terms & set(_terms(_plain_title(sop))))
                ranked.append(((not in_name, -matched, not in_title, -score, sop.name), sop, terms, matched))
        # If some SOPs have every word, those with only some of the words are noise.
        every = any(r[3] == len(groups) for r in ranked) and bool(groups)
        ranked = [r for r in ranked if not every or r[3] == len(groups) or not r[0][0]]
        listed = [(sop, terms) for _, sop, terms, _ in sorted(ranked, key=lambda r: r[0])]
        if not listed:
            listed = [(s, set()) for s in _similar(query, index, set())]

    def snippet(sop: Sop, terms: set[str]) -> str:
        lines = "\n".join(sop.chunks).split("\n")
        line = next((x for x in lines if terms & set(_terms(x))), "") if terms else ""
        return line if len(line) <= SNIPPET_CHARS else line[:SNIPPET_CHARS].rstrip() + "…"

    used = set(_terms(query))
    typed = f" {query.casefold()} "
    synonyms = [f for short, forms in _synonyms.items() if short.lower() in used for f in [short, *forms]
                if f" {f.casefold()} " not in typed]
    return {"sops": [{"id": s.id, "name": s.name, "file_name": s.path.name, "folder": s.folder,
                      "snippet": snippet(s, terms)} for s, terms in listed],
            "total": len(index.sops), "synonyms": synonyms, "note": None}


def prompt_block(sops: list[SopMatch]) -> str:
    if not sops:
        return ""
    body = "\n".join(f"<sop>\n<name>{s.name}</name>\n<text>\n{s.text}\n</text>\n</sop>" for s in sops)
    return ("\n\n<sops>\nThe company's own procedures that a search matched to this ticket. Some may not be "
            f"relevant. Their screenshots are not included.\n{body}\n</sops>")


def reset_for_tests() -> None:
    global _index, _checked_at, _text_cache, _vector_cache, _synonyms
    global _pictures, _pictures_note, _picture_cache, _database
    global _next_check, _source_note, _folder_view
    _next_check, _source_note, _folder_view = 0.0, None, _NO_FOLDERS
    _synonyms = {}
    _pictures, _pictures_note, _picture_cache, _database = None, None, {}, None
    _index, _checked_at, _text_cache, _vector_cache = None, 0.0, {}, {}
