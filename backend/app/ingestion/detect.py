"""Content-based format detection. Extensions are hints; bytes decide."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import UnsupportedFileError

PARQUET_MAGIC = b"PAR1"
SNIFF_BYTES = 64 * 1024
CANDIDATE_DELIMITERS = ",;\t|"
SUPPORTED_ENCODINGS = ("utf-8", "utf-8-sig", "cp1252", "latin-1")


@dataclass(slots=True)
class DetectedFormat:
    file_format: str  # csv | json | ndjson | parquet
    encoding: str | None = None
    delimiter: str | None = None


def detect_encoding(sample: bytes) -> str:
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        # A multi-byte char may be cut at the sample boundary; ignore a short tail.
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as exc:
        if exc.reason == "unexpected end of data":  # multi-byte char cut by the sample boundary
            return "utf-8"
    try:
        sample.decode("cp1252")
        return "cp1252"
    except UnicodeDecodeError:
        return "latin-1"


def _looks_binary(sample: bytes) -> bool:
    if b"\x00" in sample:
        return True
    text_chars = bytes(range(32, 127)) + b"\n\r\t\f\b"
    nontext = sample.translate(None, text_chars)
    # High-bit bytes are legal in text encodings; only control characters are suspicious.
    control = sum(1 for b in nontext if b < 32)
    return len(sample) > 0 and control / len(sample) > 0.05


def sniff_delimiter(text: str) -> str:
    lines = [ln for ln in text.splitlines()[:50] if ln.strip()]
    if not lines:
        raise UnsupportedFileError("CSV file is empty")
    try:
        return csv.Sniffer().sniff("\n".join(lines), delimiters=CANDIDATE_DELIMITERS).delimiter
    except csv.Error:
        # Fall back to the candidate with the most consistent non-zero count per line.
        best, best_score = ",", -1.0
        for d in CANDIDATE_DELIMITERS:
            counts = [ln.count(d) for ln in lines]
            if counts[0] == 0:
                continue
            score = sum(1 for c in counts if c == counts[0]) / len(counts)
            if score > best_score:
                best, best_score = d, score
        return best


def detect_format(
    path: Path, declared: str | None = None, delimiter: str | None = None, encoding: str | None = None
) -> DetectedFormat:
    """Detect the real format of a stored file and check it against the declared format."""
    size = path.stat().st_size
    if size == 0:
        raise UnsupportedFileError("File is empty")
    with open(path, "rb") as fh:
        head = fh.read(SNIFF_BYTES)
        if size >= 8:
            fh.seek(-4, io.SEEK_END)
            tail = fh.read(4)
        else:
            tail = b""

    if head.startswith(PARQUET_MAGIC):
        if tail != PARQUET_MAGIC:
            raise UnsupportedFileError("Parquet file is truncated or corrupt (missing footer magic)")
        detected = DetectedFormat("parquet")
    else:
        if _looks_binary(head):
            raise UnsupportedFileError("File content is binary and not a supported format")
        enc = encoding or detect_encoding(head)
        if enc not in SUPPORTED_ENCODINGS:
            raise UnsupportedFileError(f"Unsupported encoding {enc!r}")
        text = head.decode(enc, errors="replace").lstrip("﻿")
        stripped = text.lstrip()
        if stripped.startswith("["):
            detected = DetectedFormat("json", encoding=enc)
        elif stripped.startswith("{"):
            # NDJSON means every line is one complete object. A pretty-printed single object (e.g. a config
            # file) also starts with "{" but its first line is not valid JSON on its own: reject it clearly
            # instead of parsing each line as a "record".
            first_line, newline, _ = stripped.partition("\n")
            if newline:
                try:
                    first = json.loads(first_line.strip())
                except json.JSONDecodeError:
                    first = None
                if not isinstance(first, dict):
                    raise UnsupportedFileError(
                        "This JSON file is a single multi-line object, not a dataset. Upload a JSON array of "
                        "records ([{...}, {...}]) or newline-delimited JSON (one complete object per line)."
                    )
            detected = DetectedFormat("ndjson", encoding=enc)
        else:
            if delimiter is not None and (len(delimiter) != 1 or delimiter in '"\r\n'):
                raise UnsupportedFileError("Delimiter must be a single character other than quote/newline")
            detected = DetectedFormat("csv", encoding=enc, delimiter=delimiter or sniff_delimiter(text))

    if declared:
        declared = declared.lower()
        compatible = {declared} | ({"json", "ndjson"} if declared in ("json", "ndjson") else set())
        if detected.file_format not in compatible:
            raise UnsupportedFileError(
                f"Declared format {declared!r} does not match file content ({detected.file_format})"
            )
    return detected
