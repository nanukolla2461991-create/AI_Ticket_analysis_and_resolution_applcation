"""The pictures inside SOP documents, and finding similar ones. Runs on this computer; nothing is sent anywhere.

The model is the image half of CLIP (clip-vit-base-patch32) in ONNX format: vision_model.onnx in
Backend/models/clip-vit-base-patch32 (or the folder in SOP_IMAGE_MODEL_DIR). Without it, or without the packages
(onnxruntime, numpy, pillow), `Unavailable` is raised and only the picture search is missing.
"""

import base64
import hashlib
import os
import threading
import warnings
import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from .embeddings import Unavailable

MODEL_NAME = "clip-vit-base-patch32"
DEFAULT_DIR = Path(__file__).resolve().parents[1] / "models" / MODEL_NAME
SIDE = 224            # the size of the picture the model looks at
MIN_SIDE = 80         # smaller pictures are icons and buttons
MAX_PIXELS = 50_000_000
MAX_BYTES = 20_000_000
THUMBNAIL = (420, 280)
MEAN, SPREAD = (0.48145466, 0.4578275, 0.40821073), (0.26862954, 0.26130258, 0.27577711)

_lock = threading.Lock()
_session = None


@dataclass
class Picture:
    name: str
    hash: str
    content: bytes


def model_dir() -> Path:
    configured = os.getenv("SOP_IMAGE_MODEL_DIR", "").strip().strip('"')
    return Path(configured) if configured else DEFAULT_DIR


def _load():
    global _session
    with _lock:
        if _session is None:
            path = model_dir() / "vision_model.onnx"
            if not path.is_file():
                raise Unavailable("The image search model is not installed (see README).")
            try:
                import onnxruntime
                import PIL.Image  # noqa: F401
            except ImportError as exc:
                raise Unavailable("The image search packages are not installed (see README).") from exc
            try:
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = 2  # leave the computer usable while SOPs are indexed
                _session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
            except Exception as exc:
                raise Unavailable("The image search model could not be loaded.") from exc
        return _session


def _open(content: bytes):
    """The picture in RGB on a white background, or None if it can't be read or is unreasonably large."""
    from PIL import Image

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            image = Image.open(BytesIO(content))
            if image.width * image.height > MAX_PIXELS:
                return None
            image = image.convert("RGBA")
        white = Image.new("RGBA", image.size, "white")
        white.alpha_composite(image)
        return white.convert("RGB")
    except Exception:  # damaged files and formats Pillow doesn't know (SVG, WDP)
        return None


def extract(path: Path) -> list[Picture]:
    """The pictures in a Word, PowerPoint, Excel or PDF file, without icons and repeats."""
    found: list[tuple[str, bytes]] = []
    try:
        if path.suffix.lower() == ".pdf":
            from pypdf import PdfReader

            for number, page in enumerate(PdfReader(path).pages, start=1):
                found += [(f"page {number}: {image.name}", image.data) for image in page.images]
        else:
            with zipfile.ZipFile(path) as z:
                found = [(Path(i.filename).name, z.read(i)) for i in z.infolist()
                         if "/media/" in i.filename and 0 < i.file_size <= MAX_BYTES]
    except Exception:  # keep what was read before the damaged part
        pass
    pictures, seen = [], set()
    for name, content in found:
        digest = hashlib.sha256(content).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        image = _open(content)
        if image is not None and min(image.size) >= MIN_SIDE:
            pictures.append(Picture(name, digest, content))
    return pictures


def embed(contents: list[bytes]):
    """One vector of length 1 per picture, as rows of a numpy array."""
    session = _load()
    import numpy as np
    from PIL import Image

    rows = []
    for content in contents:
        image = _open(content)
        if image is None:
            raise ValueError("not a readable picture")
        # The whole picture, squeezed to a square: the model's usual crop would cut the sides off screenshots.
        pixels = np.asarray(image.resize((SIDE, SIDE), Image.Resampling.BICUBIC), dtype=np.float32) / 255
        pixels = ((pixels - np.array(MEAN, np.float32)) / np.array(SPREAD, np.float32)).transpose(2, 0, 1)[None]
        vector = session.run(["image_embeds"], {session.get_inputs()[0].name: pixels})[0][0]
        rows.append(vector / np.linalg.norm(vector))
    return np.stack(rows).astype(np.float32)


def thumbnail(content: bytes) -> str:
    """A small JPEG as a data: address, which the page can show without a separate signed-in request."""
    image = _open(content)
    if image is None:
        return ""
    image.thumbnail(THUMBNAIL)
    out = BytesIO()
    image.save(out, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()
