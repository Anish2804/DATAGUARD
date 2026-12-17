"""Format detection, safe storage and chunked readers."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.core.errors import FileTooLargeError, IngestionError, ResourceLimitError, UnsupportedFileError
from app.ingestion.detect import detect_encoding, detect_format, sniff_delimiter
from app.ingestion.readers import (
    CsvReader,
    JsonReader,
    ParquetReader,
    ReaderOptions,
    json_depth_exceeds,
    open_reader,
    rechunk,
)
from app.ingestion.storage import (
    UnsafePathError,
    ensure_within,
    promote,
    remove_file,
    safe_join,
    sanitize_display_name,
    stream_to_temp,
)


def write(tmp_path: Path, name: str, content: str | bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(content.encode() if isinstance(content, str) else content)
    return p


# ------------------------------------------------------------------------------------------ storage


def test_safe_join_blocks_traversal(tmp_path: Path) -> None:
    assert safe_join(tmp_path, "a.csv") == (tmp_path / "a.csv").resolve()
    for bad in ("../x", "..\\x", "/etc/passwd", "a/../../x"):
        with pytest.raises(UnsafePathError):
            safe_join(tmp_path / "sub", bad)
    with pytest.raises(UnsafePathError):
        ensure_within(tmp_path / "sub", tmp_path / "other.csv")
    assert remove_file(tmp_path / "sub", tmp_path / "other.csv") is False


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\x\\data.csv", "data.csv"),
        ("a<b>.csv", "ab.csv"),
        (None, "upload"),
        ("", "upload"),
    ],
)
def test_sanitize_display_name(raw: str | None, clean: str) -> None:
    assert sanitize_display_name(raw) == clean


def test_stream_to_temp_enforces_limit_and_cleans_up(tmp_path: Path) -> None:
    with pytest.raises(FileTooLargeError):
        stream_to_temp(io.BytesIO(b"x" * 101), tmp_path, max_bytes=100)
    assert list(tmp_path.iterdir()) == []
    stored = stream_to_temp(io.BytesIO(b"a,b\n1,2\n"), tmp_path, max_bytes=100)
    assert stored.size_bytes == 8 and len(stored.sha256) == 64
    final = promote(stored, tmp_path / "store", "csv")
    assert final.path.suffix == ".csv" and final.path.parent == (tmp_path / "store").resolve()
    assert remove_file(tmp_path / "store", final.path) is True


# ---------------------------------------------------------------------------------------- detection


def test_detect_formats_by_content_not_extension(tmp_path: Path) -> None:
    assert detect_format(write(tmp_path, "x.json", "a;b\n1;2\n")).file_format == "csv"
    assert detect_format(write(tmp_path, "x.csv", ' [{"a":1}]')).file_format == "json"
    assert detect_format(write(tmp_path, "x.txt", '{"a":1}\n{"a":2}\n')).file_format == "ndjson"
    pq.write_table(pa.table({"a": [1]}), tmp_path / "p.bin")
    assert detect_format(tmp_path / "p.bin").file_format == "parquet"


def test_pretty_printed_single_object_is_not_ndjson(tmp_path: Path) -> None:
    pretty = "\n".join(["{", '  "format": "workflow/v1",', '  "tasks": [', '    {"name": "a"}', "  ]", "}", ""])
    with pytest.raises(UnsupportedFileError, match="single multi-line object"):
        detect_format(write(tmp_path, "cfg.json", pretty))
    # A genuine NDJSON file (first line is a complete object) is still accepted.
    ndjson = "\n".join(['{"a": 1}', '{"a": 2}', ""])
    assert detect_format(write(tmp_path, "ok.json", ndjson)).file_format == "ndjson"
    # Single-line object without a trailing newline is one NDJSON record.
    assert detect_format(write(tmp_path, "one.json", '{"a": 1}')).file_format == "ndjson"


def test_detect_rejects_bad_inputs(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedFileError, match="empty"):
        detect_format(write(tmp_path, "e.csv", b""))
    with pytest.raises(UnsupportedFileError, match="binary"):
        detect_format(write(tmp_path, "b.csv", b"\x00\x01\x02" * 100))
    with pytest.raises(UnsupportedFileError, match="truncated"):
        detect_format(write(tmp_path, "t.parquet", b"PAR1" + b"x" * 100))
    with pytest.raises(UnsupportedFileError, match="does not match"):
        detect_format(write(tmp_path, "m.csv", "a,b\n1,2\n"), declared="parquet")
    with pytest.raises(UnsupportedFileError, match="Delimiter"):
        detect_format(write(tmp_path, "d.csv", "a,b\n1,2\n"), delimiter="ab")
    assert detect_format(write(tmp_path, "j.json", "[]"), declared="ndjson").file_format == "json"


def test_encoding_and_delimiter_sniffing() -> None:
    assert detect_encoding(b"\xef\xbb\xbfa,b") == "utf-8-sig"
    assert detect_encoding("café".encode()) == "utf-8"
    assert detect_encoding("caf\xe9 x".encode("cp1252")) == "cp1252"
    assert sniff_delimiter("a\tb\tc\n1\t2\t3\n") == "\t"
    assert sniff_delimiter("a|b\n1|2\n") == "|"
    with pytest.raises(UnsupportedFileError):
        sniff_delimiter("\n\n")


# ---------------------------------------------------------------------------------------------- CSV


def test_csv_reader_quotes_nulls_malformed_and_offsets(tmp_path: Path) -> None:
    p = write(tmp_path, "a.csv", 'id,name,note\n1,"Smith, J","x"\n2,bob\n3,,"multi\nline"\n4,NULL,  \n5,"q""uote",z\n')
    r = CsvReader(p, ReaderOptions(chunk_size=2))
    chunks = list(r.iter_chunks())
    df = pd.concat([c.df for c in chunks])
    assert [c.offset for c in chunks] == [0, 2]
    assert df.index.tolist() == [0, 1, 2, 3]
    assert df["name"].tolist()[0] == "Smith, J" and pd.isna(df["name"].iloc[1]) and pd.isna(df["name"].iloc[2])
    assert df["note"].iloc[1] == "multi\nline" and df["note"].iloc[2] == "  " and df["name"].iloc[3] == 'q"uote'
    assert r.report.malformed_count == 1
    assert r.report.malformed_samples[0].location == 3 and r.report.malformed_samples[0].text == "2,bob"
    assert list(r.iter_chunks(columns=["id"]))[0].df.columns.tolist() == ["id"]
    with pytest.raises(IngestionError, match="Unknown columns"):
        list(r.iter_chunks(columns=["nope"]))


@pytest.mark.parametrize(
    ("content", "match"), [("a,,b\n1,2,3\n", "empty column"), ("a,a\n1,2\n", "duplicate"), ("", "no header")]
)
def test_csv_header_validation(tmp_path: Path, content: str, match: str) -> None:
    with pytest.raises(IngestionError, match=match):
        CsvReader(write(tmp_path, "h.csv", content)).columns()


def test_csv_encoding_cp1252_and_record_limit(tmp_path: Path) -> None:
    p = write(tmp_path, "e.csv", "id;café\n1;naïve\n2;x\n3;y\n".encode("cp1252"))
    r = CsvReader(p, ReaderOptions(encoding="cp1252", delimiter=";"))
    assert r.columns() == ["id", "café"]
    assert list(r.iter_chunks())[0].df["café"].tolist() == ["naïve", "x", "y"]
    limited = CsvReader(p, ReaderOptions(encoding="cp1252", delimiter=";", max_records=2, chunk_size=1))
    with pytest.raises(ResourceLimitError):
        list(limited.iter_chunks())


def test_csv_invalid_utf8_body_raises(tmp_path: Path) -> None:
    p = write(tmp_path, "bad.csv", b"id,n\n1,ok\n2,\xff\xfe\n")
    with pytest.raises(IngestionError):
        list(CsvReader(p).iter_chunks())


# --------------------------------------------------------------------------------------------- JSON


def test_json_array_streaming_across_buffer_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.ingestion.readers as readers

    monkeypatch.setattr(readers, "JSON_READ_SIZE", 7)  # force many partial reads
    recs = [{"id": i, "v": "x" * (i % 5), "n": i * 1.5, "big": 12345678901234} for i in range(50)]
    p = write(tmp_path, "a.json", "\n[\n" + ",\n".join(json.dumps(r) for r in recs) + "\n]\n")
    df = pd.concat([c.df for c in JsonReader(p, ReaderOptions(chunk_size=8)).iter_chunks()])
    assert len(df) == 50 and df["id"].tolist() == list(range(50)) and df["big"].iloc[-1] == 12345678901234


def test_json_array_nested_depth_and_non_objects(tmp_path: Path) -> None:
    deep = {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}}
    p = write(tmp_path, "n.json", json.dumps([{"x": {"y": [1, 2]}}, 5, deep, {"x": None, "z": 1}]))
    r = JsonReader(p, ReaderOptions(json_max_depth=5))
    df = pd.concat([c.df for c in r.iter_chunks()])
    assert df["x"].iloc[0] == '{"y":[1,2]}'
    assert len(df) == 2 and r.report.malformed_count == 2
    assert r.report.extra["records_with_inconsistent_keys"] == 1
    reasons = {m.reason for m in r.report.malformed_samples}
    assert any("not an object" in x for x in reasons) and any("depth" in x for x in reasons)
    assert json_depth_exceeds({"a": [[1]]}, 2) and not json_depth_exceeds({"a": [1]}, 2)


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ('{"a":1}', "array"),
        ('[{"a":1},', "end of JSON"),
        ('[{"a":1} {"a":2}]', "expected ','"),
        ('[{"a":1]', "Malformed"),
        ('[{"a":1}] extra', "after the JSON array"),
    ],
)
def test_json_array_syntax_errors(tmp_path: Path, content: str, match: str) -> None:
    with pytest.raises(IngestionError, match=match):
        list(JsonReader(write(tmp_path, "s.json", content)).iter_chunks())


def test_ndjson_records_malformed_lines(tmp_path: Path) -> None:
    p = write(tmp_path, "a.ndjson", '{"a":1,"b":{"x":[1]}}\n{bad\n\n[1]\n{"a":null,"c":"z"}\n')
    r = JsonReader(p, ndjson=True)
    df = pd.concat([c.df for c in r.iter_chunks()])
    assert len(df) == 2 and r.report.malformed_count == 2
    assert [m.location for m in r.report.malformed_samples] == [2, 4]
    assert r.columns() == ["a", "b", "c"]
    with pytest.raises(IngestionError, match="no records"):
        JsonReader(write(tmp_path, "e.ndjson", "\n\n"), ndjson=True).columns()


def test_json_projection_fills_missing_keys(tmp_path: Path) -> None:
    p = write(tmp_path, "p.json", json.dumps([{"a": 1}, {"b": 2}]))
    df = next(JsonReader(p).iter_chunks(columns=["a", "b"])).df
    assert df.columns.tolist() == ["a", "b"] and pd.isna(df["b"].iloc[0]) and pd.isna(df["a"].iloc[1])


# ------------------------------------------------------------------------------------------ Parquet


def test_parquet_metadata_batches_projection_and_nested(tmp_path: Path) -> None:
    p = tmp_path / "e.parquet"
    pq.write_table(
        pa.table({"a": [1, None, 3, 4, 5], "s": ["x", None, "z", "w", "v"], "l": [[1], [2, 3], None, [], [4]]}),
        p,
        row_group_size=2,
    )
    r = ParquetReader(p, ReaderOptions(chunk_size=3))
    md = r.native_metadata()
    assert md["num_rows"] == 5 and md["num_row_groups"] == 3
    assert {c["name"]: c["null_count"] for c in md["columns"]}["a"] == 1
    chunks = list(r.iter_chunks())
    assert [c.size for c in chunks] == [3, 2] and chunks[0].df["l"].iloc[1] == "[2,3]"
    assert list(r.iter_chunks(columns=["s"]))[0].df.columns.tolist() == ["s"]
    with pytest.raises(IngestionError):
        list(r.iter_chunks(columns=["missing"]))
    with pytest.raises(ResourceLimitError):
        list(ParquetReader(p, ReaderOptions(max_records=4)).iter_chunks())
    bad = write(tmp_path, "bad.parquet", b"PAR1garbagePAR1")
    with pytest.raises(IngestionError):
        ParquetReader(bad).columns()


def test_rechunk_exact_sizes() -> None:
    batches = [pa.record_batch({"a": list(range(n))}) for n in (3, 0, 5, 1, 7)]
    assert [t.num_rows for t in rechunk(batches, 4)] == [4, 4, 4, 4]
    assert [t.num_rows for t in rechunk(batches, 100)] == [16]


def test_open_reader_dispatch(tmp_path: Path) -> None:
    assert isinstance(open_reader(tmp_path / "x", "csv"), CsvReader)
    assert open_reader(tmp_path / "x", "ndjson").ndjson is True  # type: ignore[attr-defined]
    with pytest.raises(IngestionError):
        open_reader(tmp_path / "x", "xml")
