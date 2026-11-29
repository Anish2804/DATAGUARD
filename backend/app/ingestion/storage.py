"""Safe file storage: server-generated names, size limits, approved directories only."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from app.core.errors import DataGuardError, FileTooLargeError

_COPY_BUFSIZE = 1024 * 1024
ALLOWED_EXTENSIONS = {"csv": ".csv", "json": ".json", "ndjson": ".ndjson", "parquet": ".parquet"}


class UnsafePathError(DataGuardError):
    status_code = 400
    code = "unsafe_path"


def safe_join(base: Path, name: str) -> Path:
    """Resolve `name` inside `base`; refuse anything that escapes it (path traversal).

    Backslashes and NUL bytes are rejected on every OS so behaviour does not depend on the platform's separator.
    """
    if "\\" in name or "\x00" in name:
        raise UnsafePathError("Path contains a forbidden character")
    base = base.resolve()
    candidate = (base / name).resolve()
    if candidate != base and base not in candidate.parents:
        raise UnsafePathError("Path escapes the approved directory")
    return candidate


def ensure_within(base: Path, path: str | Path) -> Path:
    p = Path(path).resolve()
    base = base.resolve()
    if base not in p.parents:
        raise UnsafePathError("Path is outside the approved directory")
    return p


def sanitize_display_name(filename: str | None) -> str:
    """Keep only the final component of a client filename, for display purposes only."""
    name = (filename or "upload").replace("\\", "/").split("/")[-1].strip()
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    return name[:200] or "upload"


@dataclass(slots=True)
class StoredFile:
    path: Path
    storage_filename: str
    size_bytes: int
    sha256: str


def stream_to_temp(src: BinaryIO, tmp_dir: Path, max_bytes: int) -> StoredFile:
    """Copy an upload stream to a temp file, enforcing the size limit while streaming."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.part"
    path = safe_join(tmp_dir, name)
    digest = hashlib.sha256()
    size = 0
    try:
        with open(path, "wb") as out:
            while True:
                buf = src.read(_COPY_BUFSIZE)
                if not buf:
                    break
                size += len(buf)
                if size > max_bytes:
                    raise FileTooLargeError(f"Upload exceeds the maximum size of {max_bytes} bytes")
                digest.update(buf)
                out.write(buf)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return StoredFile(path=path, storage_filename=name, size_bytes=size, sha256=digest.hexdigest())


def promote(tmp: StoredFile, storage_dir: Path, file_format: str) -> StoredFile:
    """Move a validated temp file into permanent storage under a new UUID name."""
    storage_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ALLOWED_EXTENSIONS[file_format]}"
    dest = safe_join(storage_dir, name)
    shutil.move(str(tmp.path), dest)
    return StoredFile(path=dest, storage_filename=name, size_bytes=tmp.size_bytes, sha256=tmp.sha256)


def remove_file(base: Path, path: str | Path) -> bool:
    try:
        p = ensure_within(base, path)
    except UnsafePathError:
        return False
    if p.exists():
        os.remove(p)
        return True
    return False
