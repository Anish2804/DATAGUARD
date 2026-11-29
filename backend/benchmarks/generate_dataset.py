"""Generate the labelled synthetic `customer_data` dataset.

All values are synthetic (no real personal data). Defects are injected at documented rates and every
injected defect is recorded in a ground-truth label file, keyed by the rule instance that must detect it
(see benchmarks/workload.py).

Usage:
    uv run python -m benchmarks.generate_dataset --rows 100000 --out ../data/generated
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

FIRST = [
    "Alex",
    "Sam",
    "Jordan",
    "Taylor",
    "Morgan",
    "Casey",
    "Riley",
    "Jamie",
    "Avery",
    "Quinn",
    "Parker",
    "Rowan",
    "Skyler",
    "Dakota",
    "Reese",
    "Emerson",
    "Finley",
    "Harper",
    "Kendall",
    "Logan",
    "Micah",
    "Noel",
    "Oakley",
    "Peyton",
    "Sage",
    "Tatum",
    "Blair",
    "Cameron",
    "Drew",
    "Elliot",
]
LAST = [
    "Arden",
    "Bexley",
    "Calder",
    "Dorsey",
    "Ellery",
    "Fenwick",
    "Garnet",
    "Hollis",
    "Ingram",
    "Jessup",
    "Kestrel",
    "Lomax",
    "Merritt",
    "Norwood",
    "Oakes",
    "Pemberton",
    "Quill",
    "Radley",
    "Sutter",
    "Thorne",
    "Upton",
    "Vance",
    "Whitlock",
    "Yardley",
    "Zeller",
    "Ashby",
    "Brook",
    "Corwin",
    "Darby",
    "Easton",
]
DOMAINS = ["example.com", "example.org", "mail.example.net", "test.example.io"]
COUNTRIES = ["US", "GB", "DE", "FR", "IN", "CA", "AU", "JP", "BR", "ES"]
STATUSES = ["active", "inactive", "suspended", "closed"]
STATUS_P = [0.6, 0.25, 0.1, 0.05]

COLUMNS = [
    "customer_id",
    "full_name",
    "email",
    "phone",
    "age",
    "country",
    "registration_date",
    "account_status",
    "annual_income",
]

# Defect rates (fraction of records). Documented in BENCHMARKS.md.
RATES: dict[str, float] = {
    "email_missing": 0.02,
    "email_invalid": 0.02,
    "name_blank": 0.01,
    "name_too_long": 0.002,
    "phone_missing": 0.01,
    "phone_invalid": 0.02,
    "age_negative": 0.01,
    "age_too_high": 0.005,
    "age_non_numeric": 0.003,
    "age_decimal": 0.002,
    "country_unexpected": 0.015,
    "status_unexpected": 0.005,
    "date_invalid": 0.01,
    "date_out_of_range": 0.005,
    "income_outlier": 0.005,
    "id_malformed": 0.003,
    "duplicate_id": 0.005,
    "duplicate_row": 0.005,
    "tricky_valid": 0.005,  # per column group: boundary / unusual-but-valid values (no label)
    "email_international": 0.001,  # RFC 6531 addresses: a documented limitation of EMAIL_FORMAT
}

BAD_EMAILS = [
    lambda e: e.replace("@", ""),
    lambda e: e.replace("@", "@@"),
    lambda e: e.split(".")[0] + "@nodot",
    lambda e: e.replace(".", "..", 1),
    lambda e: " " + e.replace("@", " @"),
    lambda e: "@" + e.split("@")[1],
    lambda e: e + ".c0m",
]
BAD_PHONES = ["12345", "+1-555-CALL-NOW", "555 0100", "+0441234567", "phone", "+1234567890123456", "(555) 01"]
BAD_COUNTRIES = ["XX", "usa", "Narnia", "U.S.", "gb", "ZZ", "Atlantis"]
BAD_STATUSES = ["ACTIVE", "Closed", "unknown", "pending", "deleted"]
BAD_DATES = ["2021-13-45", "not a date", "31/12/2020", "2020-02-30", "2019/07/04", "20200101", "2021-6-1x"]


def _mask(rng: np.random.Generator, n: int, rate: float, eligible: np.ndarray | None = None) -> np.ndarray:
    m = rng.random(n) < rate
    return m & eligible if eligible is not None else m


def generate(rows: int, seed: int = 20240601) -> tuple[pd.DataFrame, dict[str, np.ndarray]]:
    rng = np.random.default_rng(seed)
    n = rows
    idx = np.arange(n)
    first = rng.choice(FIRST, n)
    last = rng.choice(LAST, n)
    df = pd.DataFrame(
        {
            "customer_id": [f"CUST-{i + 1:07d}" for i in idx],
            "full_name": np.char.add(np.char.add(first, " "), last),
            "email": [
                f"{f.lower()}.{la.lower()}{i + 1}@{d}"
                for f, la, i, d in zip(first, last, idx, rng.choice(DOMAINS, n), strict=True)
            ],
            "phone": [
                f"+1{a}{b:02d}{c}{d:02d}{e:04d}"
                for a, b, c, d, e in zip(
                    rng.integers(2, 10, n),
                    rng.integers(0, 100, n),
                    rng.integers(2, 10, n),
                    rng.integers(0, 100, n),
                    rng.integers(0, 10000, n),
                    strict=True,
                )
            ],
            "age": rng.integers(18, 91, n).astype(str),
            "country": rng.choice(COUNTRIES, n),
            "registration_date": (
                pd.Timestamp("2015-01-01") + pd.to_timedelta(rng.integers(0, 4017, n), unit="D")
            ).strftime("%Y-%m-%d"),
            "account_status": rng.choice(STATUSES, n, p=STATUS_P),
            "annual_income": np.round(np.clip(rng.normal(65000, 15000, n), 20000, 110000), 2),
        }
    ).astype({c: object for c in COLUMNS if c != "annual_income"})

    L: dict[str, np.ndarray] = {}

    def label(key: str, mask: np.ndarray) -> None:
        L[key] = L.get(key, np.zeros(n, dtype=bool)) | mask

    # email: missing XOR invalid
    u = rng.random(n)
    miss = u < RATES["email_missing"]
    bad = (u >= RATES["email_missing"]) & (u < RATES["email_missing"] + RATES["email_invalid"])
    for i in np.flatnonzero(bad):
        df.at[i, "email"] = BAD_EMAILS[i % len(BAD_EMAILS)](df.at[i, "email"])
    df.loc[miss, "email"] = None
    label("REQUIRED_NOT_NULL:email", miss)
    label("EMAIL_FORMAT:email", bad)

    # full_name: blank XOR too long
    u = rng.random(n)
    blank = u < RATES["name_blank"]
    long_ = (u >= RATES["name_blank"]) & (u < RATES["name_blank"] + RATES["name_too_long"])
    df.loc[blank, "full_name"] = "   "
    df.loc[long_, "full_name"] = df.loc[long_, "full_name"].map(lambda s: (s + " ") * 8)
    label("BLANK_STRING_CHECK:full_name", blank)
    label("STRING_LENGTH:full_name", long_)

    # phone: missing XOR invalid
    u = rng.random(n)
    pmiss = u < RATES["phone_missing"]
    pbad = (u >= RATES["phone_missing"]) & (u < RATES["phone_missing"] + RATES["phone_invalid"])
    df.loc[pbad, "phone"] = [BAD_PHONES[i % len(BAD_PHONES)] for i in np.flatnonzero(pbad)]
    df.loc[pmiss, "phone"] = None
    label("PHONE_FORMAT:phone", pbad)

    # age: negative | too high | non-numeric | decimal (exclusive)
    u = rng.random(n)
    edges = np.cumsum([RATES["age_negative"], RATES["age_too_high"], RATES["age_non_numeric"], RATES["age_decimal"]])
    neg = u < edges[0]
    high = (u >= edges[0]) & (u < edges[1])
    nonnum = (u >= edges[1]) & (u < edges[2])
    dec = (u >= edges[2]) & (u < edges[3])
    df.loc[neg, "age"] = (-rng.integers(1, 50, int(neg.sum()))).astype(str)
    df.loc[high, "age"] = rng.integers(121, 300, int(high.sum())).astype(str)
    df.loc[nonnum, "age"] = rng.choice(["abc", "unknown", "forty", "N/D", "?"], int(nonnum.sum()))
    df.loc[dec, "age"] = (rng.integers(18, 90, int(dec.sum())) + 0.5).astype(str)
    label("NUMERIC_MIN_MAX:age", neg | high | nonnum)
    label("DATA_TYPE_CHECK:age", nonnum | dec)

    cbad = _mask(rng, n, RATES["country_unexpected"])
    df.loc[cbad, "country"] = rng.choice(BAD_COUNTRIES, int(cbad.sum()))
    label("ALLOWED_VALUES:country", cbad)

    sbad = _mask(rng, n, RATES["status_unexpected"])
    df.loc[sbad, "account_status"] = rng.choice(BAD_STATUSES, int(sbad.sum()))
    label("ALLOWED_VALUES:account_status", sbad)

    u = rng.random(n)
    dbad = u < RATES["date_invalid"]
    drange = (u >= RATES["date_invalid"]) & (u < RATES["date_invalid"] + RATES["date_out_of_range"])
    df.loc[dbad, "registration_date"] = rng.choice(BAD_DATES, int(dbad.sum()))
    df.loc[drange, "registration_date"] = rng.choice(
        ["2031-01-15", "1999-12-31", "2042-07-04", "1990-05-05"], int(drange.sum())
    )
    label("DATE_FORMAT:registration_date", dbad)
    label("DATE_RANGE:registration_date", dbad | drange)

    obad = _mask(rng, n, RATES["income_outlier"])
    df.loc[obad, "annual_income"] = np.round(rng.uniform(1_000_000, 5_000_000, int(obad.sum())), 2)
    label("OUTLIER_DETECTION:annual_income", obad)

    ibad = _mask(rng, n, RATES["id_malformed"])
    df.loc[ibad, "customer_id"] = [f"CUST-{i + 1}X" for i in np.flatnonzero(ibad)]
    label("REGEX_PATTERN:customer_id", ibad)

    # Tricky-but-valid values (must NOT be flagged) — they test false-positive behaviour at boundaries.
    def clean_rows(*keys: str) -> np.ndarray:
        m = np.ones(n, dtype=bool)
        for k in keys:
            m &= ~L.get(k, np.zeros(n, dtype=bool))
        return m

    rate = RATES["tricky_valid"]
    sel = _mask(rng, n, rate, clean_rows("NUMERIC_MIN_MAX:age", "DATA_TYPE_CHECK:age"))
    df.loc[sel, "age"] = rng.choice(["0", "120", " 42 ", "+30", "18"], int(sel.sum()))
    sel = _mask(rng, n, rate, clean_rows("EMAIL_FORMAT:email") & df["email"].notna().to_numpy())
    df.loc[sel, "email"] = [
        [
            f"first.last+tag{i}@sub.example.co.uk",
            f"o'brien{i}@example.com",
            f"ALEX.ARDEN{i}@EXAMPLE.COM",
            f"x{i}@a-b.example.museum",
        ][i % 4]
        for i in np.flatnonzero(sel)
    ]
    sel = _mask(rng, n, rate, clean_rows("PHONE_FORMAT:phone") & df["phone"].notna().to_numpy())
    df.loc[sel, "phone"] = [f"+1 ({p[2:5]}) {p[5:8]}-{p[8:]}" for p in df.loc[sel, "phone"]]
    sel = _mask(rng, n, rate, clean_rows("DATE_FORMAT:registration_date", "DATE_RANGE:registration_date"))
    df.loc[sel, "registration_date"] = rng.choice(
        ["2015-01-01", "2025-12-31", "2020-02-29", "2024-02-29"], int(sel.sum())
    )
    sel = _mask(rng, n, rate, clean_rows("STRING_LENGTH:full_name", "BLANK_STRING_CHECK:full_name"))
    df.loc[sel, "full_name"] = rng.choice(
        ["Al", "B" * 30 + " " + "C" * 29, "Zoë Ångström", "Mary-Jane O'Neil"], int(sel.sum())
    )

    # Documented limitation: internationalised addresses (valid under RFC 6531) are rejected by EMAIL_FORMAT,
    # which implements an ASCII RFC 5322 subset. Labelled separately so precision is reported both ways.
    lim = _mask(rng, n, RATES["email_international"], clean_rows("EMAIL_FORMAT:email") & df["email"].notna().to_numpy())
    df.loc[lim, "email"] = [f"josé.núñez{i}@example.com" for i in np.flatnonzero(lim)]
    label("LIMITATION:EMAIL_FORMAT:email", lim)

    # Duplicates: targets are drawn after the first 10% so an earlier source always exists.
    eligible = idx >= n // 10
    u = rng.random(n)
    dup_id = (u < RATES["duplicate_id"]) & eligible
    dup_row = (u >= RATES["duplicate_id"]) & (u < RATES["duplicate_id"] + RATES["duplicate_row"]) & eligible
    targets = dup_id | dup_row
    for key in L:
        L[key] = L[key].copy()
    for key in ("UNIQUE_COLUMN:customer_id", "DUPLICATE_ROW", "COMPOSITE_UNIQUENESS:email,phone"):
        L.setdefault(key, np.zeros(n, dtype=bool))
    for i in np.flatnonzero(targets):
        j = int(rng.integers(0, i))
        while targets[j] or ibad[j]:
            j = int(rng.integers(0, i))
        if dup_id[i]:
            df.at[i, "customer_id"] = df.at[j, "customer_id"]
            L["REGEX_PATTERN:customer_id"][i] = False
            L["UNIQUE_COLUMN:customer_id"][i] = True
        else:
            df.iloc[i] = df.iloc[j]
            for key in L:
                L[key][i] = L[key][j]

    # Uniqueness ground truth comes from an independent oracle (pandas.duplicated, keep="first") on the
    # final data, so incidental collisions between injected values are labelled correctly too.
    ids = df["customer_id"]
    L["UNIQUE_COLUMN:customer_id"] = (ids.duplicated(keep="first") & ids.notna()).to_numpy()
    key = df[["email", "phone"]]
    L["COMPOSITE_UNIQUENESS:email,phone"] = (key.duplicated(keep="first") & key.notna().all(axis=1)).to_numpy()
    canon = df.astype(str)
    L["DUPLICATE_ROW"] = canon.duplicated(keep="first").to_numpy()
    df.attrs["injected"] = {"duplicate_id": int(dup_id.sum()), "duplicate_row": int(dup_row.sum())}
    return df, L


def typed_for_json(df: pd.DataFrame) -> list[dict[str, Any]]:
    def age(v: Any) -> Any:
        if v is None:
            return None
        try:
            return int(v)
        except ValueError:
            try:
                return float(v)
            except ValueError:
                return v

    records = df.to_dict("records")
    for r in records:
        r["age"] = age(r["age"])
        for k, v in r.items():
            if isinstance(v, float) and np.isnan(v):
                r[k] = None
    return records


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_all(
    df: pd.DataFrame,
    labels: dict[str, np.ndarray],
    out: Path,
    stem: str = "customer_data",
    formats: tuple[str, ...] = ("csv", "json", "ndjson", "parquet"),
    seed: int = 0,
) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    if "csv" in formats:
        p = out / f"{stem}.csv"
        df.to_csv(p, index=False, na_rep="", lineterminator="\n")
        files["csv"] = p.name
    if "json" in formats or "ndjson" in formats:
        recs = typed_for_json(df)
        if "json" in formats:
            p = out / f"{stem}.json"
            p.write_text(json.dumps(recs, ensure_ascii=False), encoding="utf-8")
            files["json"] = p.name
        if "ndjson" in formats:
            p = out / f"{stem}.ndjson"
            with open(p, "w", encoding="utf-8", newline="\n") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            files["ndjson"] = p.name
    if "parquet" in formats:
        p = out / f"{stem}.parquet"
        schema = pa.schema([(c, pa.float64() if c == "annual_income" else pa.string()) for c in COLUMNS])
        pq.write_table(pa.Table.from_pandas(df, schema=schema, preserve_index=False), p, row_group_size=50_000)
        files["parquet"] = p.name
    lab_rows = [(int(i), key) for key, m in labels.items() for i in np.flatnonzero(m)]
    lab = pd.DataFrame(lab_rows, columns=["row_reference", "rule_key"]).sort_values(["row_reference", "rule_key"])
    lp = out / f"{stem}_labels.csv"
    lab.to_csv(lp, index=False, lineterminator="\n")
    any_defect = np.zeros(len(df), dtype=bool)
    for m in labels.values():
        any_defect |= m
    manifest = {
        "dataset": stem,
        "records": len(df),
        "columns": COLUMNS,
        "seed": seed,
        "rates": RATES,
        "label_counts": {k: int(m.sum()) for k, m in sorted(labels.items())},
        "injected_duplicates": df.attrs.get("injected", {}),
        "records_with_any_defect": int(any_defect.sum()),
        "files": {
            fmt: {"name": name, "sha256": sha256(out / name), "bytes": (out / name).stat().st_size}
            for fmt, name in files.items()
        },
        "labels_file": lp.name,
        "row_reference": "0-based record index in file order (header excluded)",
    }
    (out / f"{stem}_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows", type=int, default=100_000)
    ap.add_argument("--seed", type=int, default=20240601)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[2] / "data" / "generated")
    ap.add_argument("--stem", default="customer_data")
    args = ap.parse_args()
    df, labels = generate(args.rows, args.seed)
    m = write_all(df, labels, args.out, args.stem, seed=args.seed)
    print(
        json.dumps(
            {
                "records": m["records"],
                "records_with_any_defect": m["records_with_any_defect"],
                "files": {k: v["bytes"] for k, v in m["files"].items()},
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
