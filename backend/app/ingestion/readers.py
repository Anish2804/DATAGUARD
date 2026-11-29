"""Streaming, chunked dataset readers for CSV, JSON / NDJSON and Parquet.

Every reader yields `Chunk(df, offset)` where `offset` is the 0-based global record index of the
chunk's first row. `row_reference` everywhere in DATAGUARD means this record index (see
DESIGN_DECISIONS.md D3 for how malformed rows interact with it).
"""

from __future__ import annotations

import csv
import io
import json
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from app.core.errors import IngestionError, ResourceLimitError

JSON_READ_SIZE = 1024 * 1024
MAX_JSON_RECORD_CHARS = 1024 * 1024


@dataclass(slots=True)
class ReaderOptions:
    chunk_size: int = 50_000
    encoding: str | None = None
    delimiter: str | None = None
    null_tokens: list[str] = field(default_factory=lambda: ["", "NULL", "null", "NA", "N/A", "NaN", "None"])
    csv_block_size: int = 8 * 1024 * 1024
    max_malformed_stored: int = 1_000
    json_max_depth: int = 5
    max_records: int = 20_000_000


@dataclass(slots=True)
class MalformedRecord:
    location: int | None  # line number (CSV / NDJSON) or element index (JSON array)
    reason: str
    text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"location": self.location, "reason": self.reason, "text": self.text}


@dataclass(slots=True)
class ReadReport:
    records_read: int = 0
    malformed_count: int = 0
    malformed_samples: list[MalformedRecord] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "records_read": self.records_read,
            "malformed_count": self.malformed_count,
            "malformed_samples": [m.to_dict() for m in self.malformed_samples],
            **self.extra,
        }


@dataclass(slots=True)
class Chunk:
    df: pd.DataFrame
    offset: int

    @property
    def size(self) -> int:
        return len(self.df)


class DatasetReader(ABC):
    file_format: str

    def __init__(self, path: Path, options: ReaderOptions | None = None) -> None:
        self.path = Path(path)
        self.options = options or ReaderOptions()
        self.report = ReadReport()

    @abstractmethod
    def columns(self) -> list[str]:
        """Column names available without a full scan (header / footer / first records)."""

    @abstractmethod
    def _iter_frames(self, columns: list[str] | None, chunk_size: int) -> Iterator[pd.DataFrame]: ...

    def iter_chunks(self, columns: list[str] | None = None, chunk_size: int | None = None) -> Iterator[Chunk]:
        """Yield chunks. A new scan resets the read report."""
        self.report = ReadReport()
        size = chunk_size or self.options.chunk_size
        offset = 0
        for df in self._iter_frames(columns, size):
            if len(df) == 0:
                continue
            df.index = pd.RangeIndex(offset, offset + len(df))
            yield Chunk(df, offset)
            offset += len(df)
            self.report.records_read = offset
            if offset > self.options.max_records:
                raise ResourceLimitError(
                    f"Dataset exceeds the configured maximum of {self.options.max_records} records"
                )

    def native_metadata(self) -> dict[str, Any]:
        return {}

    def _record_malformed(self, item: MalformedRecord) -> None:
        self.report.malformed_count += 1
        if len(self.report.malformed_samples) < self.options.max_malformed_stored:
            if item.text is not None and len(item.text) > 500:
                item.text = item.text[:500] + "…"
            self.report.malformed_samples.append(item)


def rechunk(batches: Iterable[pa.RecordBatch], chunk_size: int) -> Iterator[pa.Table]:
    """Regroup arbitrary-size Arrow batches into tables of exactly `chunk_size` rows (last may be smaller)."""
    buf: list[pa.RecordBatch] = []
    n = 0
    for b in batches:
        if b.num_rows == 0:
            continue
        buf.append(b)
        n += b.num_rows
        while n >= chunk_size:
            table = pa.Table.from_batches(buf)
            yield table.slice(0, chunk_size)
            rest = table.slice(chunk_size)
            buf = rest.to_batches() if rest.num_rows else []
            n = rest.num_rows
    if n:
        yield pa.Table.from_batches(buf)


def _arrow_to_pandas(table: pa.Table) -> pd.DataFrame:
    nested = [i for i, f in enumerate(table.schema) if pa.types.is_nested(f.type)]
    df = table.to_pandas()
    for i in nested:
        name = table.schema.field(i).name
        df[name] = [
            None if v is None else json.dumps(_to_jsonable(v), separators=(",", ":"), default=str)
            for v in table.column(i).to_pylist()
        ]
    return df


def _to_jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _to_jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_to_jsonable(x) for x in v]
    return v


# --------------------------------------------------------------------------------------------- CSV


class CsvReader(DatasetReader):
    file_format = "csv"

    def __init__(self, path: Path, options: ReaderOptions | None = None) -> None:
        super().__init__(path, options)
        self._header: list[str] | None = None

    @property
    def encoding(self) -> str:
        return self.options.encoding or "utf-8"

    @property
    def delimiter(self) -> str:
        return self.options.delimiter or ","

    def columns(self) -> list[str]:
        if self._header is None:
            try:
                with open(self.path, encoding=self.encoding, newline="") as fh:
                    row = next(csv.reader(fh, delimiter=self.delimiter), None)
            except UnicodeDecodeError as exc:
                raise IngestionError(f"File is not valid {self.encoding}: {exc.reason}") from exc
            if not row:
                raise IngestionError("CSV file has no header row")
            header = [h.strip().lstrip("﻿") for h in row]
            empties = [i + 1 for i, h in enumerate(header) if not h]
            if empties:
                raise IngestionError(f"CSV header has empty column names at positions {empties}")
            seen: set[str] = set()
            dupes = sorted({h for h in header if h in seen or seen.add(h)})  # type: ignore[func-returns-value]
            if dupes:
                raise IngestionError(f"CSV header has duplicate column names: {dupes}")
            self._header = header
        return self._header

    def _handler(self, row: Any) -> str:
        self._record_malformed(
            MalformedRecord(
                location=row.number,
                reason=f"expected {row.expected_columns} fields, found {row.actual_columns}",
                text=row.text,
            )
        )
        return "skip"

    def _iter_frames(self, columns: list[str] | None, chunk_size: int) -> Iterator[pd.DataFrame]:
        header = self.columns()
        include = columns if columns is not None else header
        unknown = [c for c in include if c not in header]
        if unknown:
            raise IngestionError(f"Unknown columns requested: {unknown}")
        enc = "utf8" if self.encoding in ("utf-8", "utf-8-sig") else self.encoding
        read_opts = pacsv.ReadOptions(
            column_names=header,
            skip_rows=1,
            encoding=enc,
            # Serial parsing is required for PyArrow to report the line
            # number of malformed rows (DESIGN_DECISIONS.md D3).
            block_size=self.options.csv_block_size,
            use_threads=False,
        )
        parse_opts = pacsv.ParseOptions(
            delimiter=self.delimiter,
            quote_char='"',
            double_quote=True,
            newlines_in_values=True,
            invalid_row_handler=self._handler,
        )
        conv_opts = pacsv.ConvertOptions(
            column_types={c: pa.string() for c in header},
            null_values=self.options.null_tokens,
            strings_can_be_null=True,
            quoted_strings_can_be_null=True,
            include_columns=include,
        )
        try:
            stream = pacsv.open_csv(
                self.path, read_options=read_opts, parse_options=parse_opts, convert_options=conv_opts
            )
            for table in rechunk(stream, chunk_size):
                yield table.to_pandas()
        except (pa.ArrowInvalid, UnicodeDecodeError) as exc:
            raise IngestionError(f"CSV parsing failed: {exc}") from exc


# -------------------------------------------------------------------------------------------- JSON


def json_depth_exceeds(value: Any, max_depth: int) -> bool:
    """True if the nesting depth of `value` (a top-level object has depth 1) exceeds max_depth."""
    stack = [(value, 1)]
    while stack:
        v, d = stack.pop()
        if isinstance(v, dict):
            if d > max_depth:
                return True
            stack.extend((x, d + 1) for x in v.values())
        elif isinstance(v, list):
            if d > max_depth:
                return True
            stack.extend((x, d + 1) for x in v)
    return False


class JsonReader(DatasetReader):
    """JSON array of objects (`json`) or newline-delimited JSON (`ndjson`)."""

    def __init__(self, path: Path, options: ReaderOptions | None = None, ndjson: bool = False) -> None:
        super().__init__(path, options)
        self.file_format = "ndjson" if ndjson else "json"
        self.ndjson = ndjson
        self._columns: list[str] | None = None

    @property
    def encoding(self) -> str:
        return self.options.encoding or "utf-8"

    def columns(self) -> list[str]:
        if self._columns is None:
            keys: dict[str, None] = {}
            for i, rec in enumerate(self._iter_records(record_malformed=False)):
                keys.update(dict.fromkeys(rec))
                if i >= 999:
                    break
            if not keys:
                raise IngestionError("JSON file contains no records")
            self._columns = list(keys)
        return self._columns

    # -- parsing ------------------------------------------------------------------------------
    def _accept(self, value: Any, location: int, record_malformed: bool) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            if record_malformed:
                self._record_malformed(
                    MalformedRecord(
                        location, f"record is a {type(value).__name__}, not an object", json.dumps(value)[:500]
                    )
                )
            return None
        # Single pass over the fields; only nested values pay for the depth walk.
        for k, v in value.items():
            if isinstance(v, dict | list):
                if json_depth_exceeds(v, self.options.json_max_depth - 1):
                    if record_malformed:
                        self._record_malformed(
                            MalformedRecord(location, f"nesting depth exceeds {self.options.json_max_depth}")
                        )
                    return None
                value[k] = json.dumps(v, separators=(",", ":"))
        return value

    def _iter_records(self, record_malformed: bool = True) -> Iterator[dict[str, Any]]:
        try:
            with open(self.path, encoding=self.encoding, newline="") as fh:
                if self.encoding == "utf-8" and fh.read(1) != "﻿":
                    fh.seek(0)
                gen = self._iter_ndjson(fh, record_malformed) if self.ndjson else self._iter_array(fh, record_malformed)
                yield from gen
        except UnicodeDecodeError as exc:
            raise IngestionError(f"File is not valid {self.encoding}: {exc.reason}") from exc

    def _iter_ndjson(self, fh: io.TextIOBase, record_malformed: bool) -> Iterator[dict[str, Any]]:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            if len(line) > MAX_JSON_RECORD_CHARS:
                if record_malformed:
                    self._record_malformed(MalformedRecord(lineno, "record exceeds maximum size"))
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                if record_malformed:
                    self._record_malformed(MalformedRecord(lineno, f"invalid JSON: {exc.msg}", line.rstrip()))
                continue
            rec = self._accept(value, lineno, record_malformed)
            if rec is not None:
                yield rec

    def _iter_array(self, fh: io.TextIOBase, record_malformed: bool) -> Iterator[dict[str, Any]]:
        decoder = json.JSONDecoder()
        buf = ""
        pos = 0
        eof = False
        consumed = 0  # characters dropped from the front of buf

        def fill() -> bool:
            nonlocal buf, pos, eof, consumed
            if eof:
                return False
            data = fh.read(JSON_READ_SIZE)
            if not data:
                eof = True
                return False
            if pos > JSON_READ_SIZE:
                consumed += pos
                buf, pos = buf[pos:], 0
            buf += data
            return True

        def skip_ws() -> bool:
            nonlocal pos
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n":
                    pos += 1
                if pos < len(buf):
                    return True
                if not fill():
                    return False

        fill()
        if not skip_ws() or buf[pos] != "[":
            raise IngestionError("JSON document must be an array of objects")
        pos += 1
        index = 0
        while True:
            if not skip_ws():
                raise IngestionError("Unexpected end of JSON document (unterminated array)")
            if buf[pos] == "]":
                pos += 1
                break
            if index > 0:
                if buf[pos] != ",":
                    raise IngestionError(f"Malformed JSON near character {consumed + pos}: expected ',' or ']'")
                pos += 1
                if not skip_ws():
                    raise IngestionError("Unexpected end of JSON document")
            while True:
                try:
                    value, end = decoder.raw_decode(buf, pos)
                    # A number at the very end of the buffer may be truncated; ensure a delimiter follows.
                    if end == len(buf) and not eof and fill():
                        continue
                    break
                except json.JSONDecodeError as exc:
                    if len(buf) - pos > MAX_JSON_RECORD_CHARS or not fill():
                        raise IngestionError(
                            f"Malformed JSON in element {index} near character {consumed + exc.pos}: {exc.msg}"
                        ) from exc
            pos = end
            rec = self._accept(value, index, record_malformed)
            index += 1
            if rec is not None:
                yield rec
        if skip_ws():
            raise IngestionError(f"Unexpected content after the JSON array at character {consumed + pos}")

    def _iter_frames(self, columns: list[str] | None, chunk_size: int) -> Iterator[pd.DataFrame]:
        batch: list[dict[str, Any]] = []
        first_keys: tuple[str, ...] | None = None
        inconsistent = 0
        for rec in self._iter_records():
            keys = tuple(rec)
            if first_keys is None:
                first_keys = keys
            elif keys != first_keys and set(keys) != set(first_keys):
                inconsistent += 1
            batch.append(rec)
            if len(batch) >= chunk_size:
                yield self._frame(batch, columns)
                batch = []
        if batch:
            yield self._frame(batch, columns)
        self.report.extra["records_with_inconsistent_keys"] = inconsistent

    @staticmethod
    def _frame(batch: list[dict[str, Any]], columns: list[str] | None) -> pd.DataFrame:
        if columns is None:
            keys: dict[str, None] = {}
            for r in batch:
                keys.update(dict.fromkeys(r))
            columns = list(keys)
        return pd.DataFrame.from_records(batch, columns=columns)


# ----------------------------------------------------------------------------------------- Parquet


class ParquetReader(DatasetReader):
    file_format = "parquet"

    @contextmanager
    def _file(self) -> Iterator[pq.ParquetFile]:
        """Open with an explicitly closed handle (a failed parse must not leak a lock on Windows)."""
        with open(self.path, "rb") as fh:
            try:
                pf = pq.ParquetFile(fh)
            except (pa.ArrowInvalid, OSError) as exc:
                raise IngestionError(f"Invalid Parquet file: {exc}") from exc
            try:
                yield pf
            finally:
                pf.close()

    def columns(self) -> list[str]:
        with self._file() as f:
            return list(f.schema_arrow.names)

    def native_metadata(self) -> dict[str, Any]:
        with self._file() as f:
            return self._metadata(f)

    @staticmethod
    def _metadata(f: pq.ParquetFile) -> dict[str, Any]:
        md = f.metadata
        schema = f.schema_arrow
        null_counts: dict[str, int | None] = {}
        for ci in range(md.num_columns):
            name = md.schema.column(ci).path
            total: int | None = 0
            for rg in range(md.num_row_groups):
                stats = md.row_group(rg).column(ci).statistics
                if stats is None or not stats.has_null_count or total is None:
                    total = None
                else:
                    total += stats.null_count
            null_counts[name] = total
        return {
            "num_rows": md.num_rows,
            "num_row_groups": md.num_row_groups,
            "created_by": md.created_by,
            "columns": [
                {
                    "name": fld.name,
                    "arrow_type": str(fld.type),
                    "nullable": fld.nullable,
                    "null_count": null_counts.get(fld.name),
                }
                for fld in schema
            ],
        }

    def _iter_frames(self, columns: list[str] | None, chunk_size: int) -> Iterator[pd.DataFrame]:
        with self._file() as f:
            if columns is not None:
                unknown = [c for c in columns if c not in f.schema_arrow.names]
                if unknown:
                    raise IngestionError(f"Unknown columns requested: {unknown}")
            if f.metadata.num_rows > self.options.max_records:
                raise ResourceLimitError(
                    f"Dataset has {f.metadata.num_rows} records; the maximum is {self.options.max_records}"
                )
            try:
                batches = f.iter_batches(batch_size=chunk_size, columns=columns, use_threads=True)
                for table in rechunk(batches, chunk_size):
                    yield _arrow_to_pandas(table)
            except pa.ArrowInvalid as exc:
                raise IngestionError(f"Parquet read failed: {exc}") from exc


def open_reader(path: Path, file_format: str, options: ReaderOptions | None = None) -> DatasetReader:
    if file_format == "csv":
        return CsvReader(path, options)
    if file_format in ("json", "ndjson"):
        return JsonReader(path, options, ndjson=file_format == "ndjson")
    if file_format == "parquet":
        return ParquetReader(path, options)
    raise IngestionError(f"Unsupported format {file_format!r}")
