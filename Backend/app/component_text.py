"""The searchable text of a reusable component's file, and the text pieces that are embedded.

It works like the Reusable Component Assistant's extract.py and vector_search.py, which made the first components, so
that old and new ones are found equally well.
"""

import io
import re
import threading
import zipfile

from openpyxl import load_workbook
from pypdf import PdfReader

from . import embeddings, sops

MAX_CHARS = 1_000_000       # of the text of one file
MAX_BYTES = 50 * 1024 * 1024  # larger files are found by name and description only
MAX_ZIPPED = 20_000_000     # larger files inside a ZIP are only named
PIECE_TOKENS, OVERLAP_TOKENS, CONTEXT_TOKENS = 180, 30, 64

TEXT_EXTENSIONS = set(
    "txt sql sh ksh bash pkb pks pkg pls plb prc fnc trg vw ddl ctl ldt lct log csv xml xsd xsl xslt html htm css js json "
    "java py bat cmd ps1 yaml yml md ini cfg conf properties jsp wsdl drv prog lst out tab seq idx".split())
IMAGE_EXTENSIONS = set("jpg jpeg jfif png gif bmp tif tiff webp ico heic".split())
IMAGE_STARTS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a")
_ASCII = re.compile(rb"[\x20-\x7e\t\r\n]{5,}")
_UTF16 = re.compile(rb"(?:[\x20-\x7e]\x00){5,}")


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def _looks_like_text(data: bytes) -> bool:
    sample = data[:8192]
    if b"\x00" in sample:
        return False
    return sum(32 <= b < 127 or b in (9, 10, 13) or b >= 128 for b in sample) / len(sample) > 0.95


def _strings(data: bytes) -> str:
    """The readable runs in a binary file, such as an old .doc or a form."""
    return "\n".join([m.group().decode("ascii") for m in _ASCII.finditer(data)]
                     + [m.group().decode("utf-16-le") for m in _UTF16.finditer(data)])


def _pdf(data: bytes) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages[:300])


def _xlsx(data: bytes) -> str:
    book, out = load_workbook(io.BytesIO(data), read_only=True, data_only=True), []
    try:
        for sheet in book.worksheets:
            out.append(f"# sheet {sheet.title}")
            for n, row in enumerate(sheet.iter_rows(values_only=True)):
                if n >= 5000:
                    break
                if values := [str(v) for v in row if v is not None]:
                    out.append(" | ".join(values))
    finally:
        book.close()
    return "\n".join(out)


def _zip(data: bytes, depth: int) -> str:
    out, size = [], 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            out.append(f"# file {info.filename}")
            if info.file_size > MAX_ZIPPED or depth > 1:
                continue
            out.append(_extract(info.filename, archive.read(info), depth + 1)[0])
            size += len(out[-1])
            if size > MAX_CHARS:
                break
    return "\n".join(out)


def _extract(name: str | None, data: bytes, depth: int) -> tuple[str, str]:
    if not data:
        return "", "empty"
    name = (name or "").lower().strip()
    extension = name.rsplit(".", 1)[-1] if "." in name else ""
    zipped = data[:4] == b"PK\x03\x04"
    if extension in IMAGE_EXTENSIONS or data.startswith(IMAGE_STARTS):
        return "", "image"
    try:
        if extension == "docx" or (extension in ("docm", "dotx") and zipped):
            text, status = sops._read_docx(io.BytesIO(data)), "docx"
        elif extension == "pdf" or data[:5] == b"%PDF-":
            text, status = _pdf(data), "pdf"
        elif extension in ("xlsx", "xlsm"):
            text, status = _xlsx(data), "xlsx"
        elif extension == "zip" or (zipped and extension not in ("pptx", "jar")):
            text, status = _zip(data, depth), "zip"
        elif extension in TEXT_EXTENSIONS or _looks_like_text(data):
            text, status = _decode(data), "text"
        else:
            text, status = _strings(data), "strings"
    except Exception as exc:  # a damaged or unusual file: take what is readable
        text, status = _strings(data), f"error:{type(exc).__name__}"
    return text[:MAX_CHARS], status


def extract(name: str | None, data: bytes | None) -> tuple[str, str]:
    """(text, how it was read: text, docx, pdf, xlsx, zip, image, strings, empty, too_large or error:<reason>)."""
    if data and len(data) > MAX_BYTES:
        return "", "too_large"
    text, status = _extract(name, data or b"", 0)
    return text.encode("utf-8", "replace").decode("utf-8").replace("\x00", ""), status


# ---- Text pieces -----------------------------------------------------------------------------

_lock = threading.Lock()
_tokenizer = None


def _offsets(text: str) -> list[tuple[int, int]]:
    """Where each word piece of the model starts and ends in the text."""
    global _tokenizer
    with _lock:
        if _tokenizer is None:
            path = embeddings.model_dir() / "tokenizer.json"
            if not path.is_file():
                raise embeddings.Unavailable("The semantic search model is not installed (see README).")
            from tokenizers import Tokenizer

            _tokenizer = Tokenizer.from_file(str(path))
            _tokenizer.no_truncation()
            _tokenizer.no_padding()
    return [(start, end) for start, end in _tokenizer.encode(text).offsets if end > start]


def pieces(item: dict, text: str) -> list[str]:
    """What is embedded for a file: overlapping parts of its text, each with the component's details before it."""
    context = "\n".join(f"{label}: {str(item[key])[:1500]}" for label, key in (
        ("Component", "comp_name"), ("Description", "comp_description"), ("Keywords", "comp_keywords"),
        ("File", "file_name"), ("Attachment type", "attachment_type"), ("Module", "module"), ("Status", "comp_status"),
        ("Component ID", "component_id")) if item.get(key))
    offsets = _offsets(context)
    if len(offsets) > CONTEXT_TOKENS:
        context = context[:offsets[CONTEXT_TOKENS - 1][1]].strip()

    text = text.strip()
    offsets, parts, start = _offsets(text) if text else [], [], 0
    while start < len(offsets):
        end = min(start + PIECE_TOKENS, len(offsets))
        parts.append(text[offsets[start][0]:offsets[end - 1][1]].strip())
        if end == len(offsets):
            break
        start = end - OVERLAP_TOKENS
    return [f"{context}\nContent:\n{part}".strip() for part in parts or [text]]
