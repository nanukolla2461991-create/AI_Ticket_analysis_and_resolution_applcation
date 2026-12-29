"""The folders on this computer that the SOP synchronisation reads. They are kept in Oracle (XXDOY_COMMON_SOP_FOLDERS),
and every change to the list in XXDOY_COMMON_SOP_FOLDER_HIST.

Until the first change, SOP_DIR is the only folder. That change also writes SOP_DIR to the table; from then on the
table decides, also when SOP_DIR was taken off the list.

An SOP's id is made from its path within its folder. For the "main" folder, the one from SOP_DIR, nothing else is used,
so the SOPs stored before there were more folders keep their ids. For other folders the folder's path is included, so
that files with the same name in two folders stay apart.
"""

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from . import sop_db

MAX_PATH_CHARS = 1000
DEFAULT_ID = 0  # SOP_DIR while it is not in the table


@dataclass(frozen=True)
class SopFolder:
    path: Path
    main: bool = True
    active: bool = True
    id: int = DEFAULT_ID

    def sop_id(self, relative: Path) -> str:
        key = relative.as_posix()
        if not self.main:
            key = f"{os.path.normcase(self.path)}\n{key}"  # no path has a line break, so it can't equal a main one
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    def shown(self, relative: Path) -> str:
        """A path in this folder as people see it: without where the folder is on this computer."""
        text = "" if relative == Path(".") else str(relative)
        return text if self.main else str(Path(self.path.name or str(self.path), text))


def listed(default: str | None) -> tuple[list[SopFolder], list[sop_db.FolderChange]]:
    """Every folder, the disabled ones too, in the order they were added, and the latest changes. `default`: SOP_DIR."""
    rows, changes = sop_db.load_folders()
    if rows or changes:
        return [SopFolder(Path(r.path), r.main, r.active, r.id) for r in rows], changes
    return [SopFolder(Path(default))] if default else [], []


def stored_id(folder_id: int, default: str | None) -> int:
    """The folder's id in the table. SOP_DIR is written to the table first if it isn't there yet."""
    if folder_id == DEFAULT_ID:
        for f in listed(default)[0]:
            if f.id == DEFAULT_ID:
                return sop_db.add_folders([(str(f.path), True)])[0]
    return folder_id


def _parts(path: Path) -> tuple[str, ...]:
    try:
        path = path.resolve()  # the same folder can be reached in more than one way
    except (OSError, RuntimeError):
        pass
    return Path(os.path.normcase(path)).parts


def add(text: str, default: str | None) -> None:
    """Raises ValueError, with a message for the user, if the folder can't be added."""
    text = text.strip().strip('"').strip()  # Windows' "Copy as path" adds quotes
    if not text or not Path(text).is_absolute():
        raise ValueError(r"Enter the full path of the folder, such as D:\SOP or \\server\share\SOP.")
    path = Path(os.path.normpath(text))
    if len(str(path)) > MAX_PATH_CHARS:
        raise ValueError("This path is too long.")
    if not path.is_dir():
        raise ValueError("This folder was not found. It must be a folder that the computer running the app can open.")
    known, new = listed(default)[0], _parts(path)
    for other in known:
        old = _parts(other.path)
        if new == old:
            raise ValueError("This folder is already in the list.")
        if new[:len(old)] == old:
            raise ValueError(f"This folder is inside {other.path}, which is in the list. Subfolders are read as well.")
        if old[:len(new)] == new:
            raise ValueError(f"This folder contains {other.path}, which is in the list. Remove that one first.")
    rows = [(str(f.path), True) for f in known if f.id == DEFAULT_ID]
    is_main = bool(default) and new == _parts(Path(default)) and not any(f.main for f in known)
    sop_db.add_folders([*rows, (str(path), is_main)])
