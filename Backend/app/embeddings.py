"""Text to vectors with a small AI model that runs on this computer. Nothing is sent anywhere.

The model is all-MiniLM-L6-v2 in ONNX format: model.onnx and tokenizer.json in Backend/models/all-MiniLM-L6-v2
(or the folder in SOP_MODEL_DIR). It is optional: without the files or the packages (onnxruntime, tokenizers,
numpy), `Unavailable` is raised and the SOP search uses keywords only.
"""

import os
import threading
from pathlib import Path

MODEL_NAME = "all-MiniLM-L6-v2"
DEFAULT_DIR = Path(__file__).resolve().parents[1] / "models" / MODEL_NAME
MAX_TOKENS = 256  # what the model was made for; longer text is cut off
BATCH = 16

_lock = threading.Lock()
_loaded = None  # (tokenizer, session)


class Unavailable(Exception):
    """The model can't be used; the message says why."""


def model_dir() -> Path:
    configured = os.getenv("SOP_MODEL_DIR", "").strip().strip('"')
    return Path(configured) if configured else DEFAULT_DIR


def _load():
    global _loaded
    with _lock:
        if _loaded is None:
            folder = model_dir()
            if not (folder / "model.onnx").is_file() or not (folder / "tokenizer.json").is_file():
                raise Unavailable("The semantic search model is not installed (see README).")
            try:
                import onnxruntime
                from tokenizers import Tokenizer
            except ImportError as exc:
                raise Unavailable("The semantic search packages are not installed (see README).") from exc
            try:
                tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
                tokenizer.enable_truncation(max_length=MAX_TOKENS)
                tokenizer.enable_padding()
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = 2  # leave the computer usable while SOPs are indexed
                session = onnxruntime.InferenceSession(str(folder / "model.onnx"), options,
                                                       providers=["CPUExecutionProvider"])
            except Exception as exc:  # damaged files, or a package version with another interface
                raise Unavailable("The semantic search model could not be loaded.") from exc
            _loaded = (tokenizer, session)
        return _loaded


def embed(texts: list[str]):
    """One vector of length 1 per text, as rows of a numpy array; a dot product is then the similarity."""
    tokenizer, session = _load()
    import numpy as np

    rows = []
    for start in range(0, len(texts), BATCH):
        encoded = tokenizer.encode_batch(texts[start:start + BATCH])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        hidden = session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
        mean = (hidden * mask[..., None]).sum(axis=1) / mask.sum(axis=1)[:, None]
        rows.append(mean / np.linalg.norm(mean, axis=1, keepdims=True))
    return np.concatenate(rows)
