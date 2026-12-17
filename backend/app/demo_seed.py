"""Fill an empty database with the shared sample datasets (run while building the demo image)."""

from __future__ import annotations

from pathlib import Path

from app.core.config import get_settings
from app.db.session import session_scope
from app.main import sync_rule_catalogue
from app.services.datasets import upload_dataset
from app.services.profiling import run_profiling
from app.services.validation import create_validation_job, run_validation
from benchmarks.generate_dataset import generate, write_all
from benchmarks.workload import plan


def seed(path: Path, validate: bool) -> None:
    settings = get_settings()
    with open(path, "rb") as fh, session_scope() as db:
        ds, job = upload_dataset(db, settings, fh, path.name, None)
    if run_profiling(job.id) != "completed":
        raise RuntimeError(f"profiling {path.name} failed")
    if validate:
        with session_scope() as db:
            vjob = create_validation_job(db, settings, ds.id, plan(), None, None)
        if run_validation(vjob.id) != "completed":
            raise RuntimeError(f"validating {path.name} failed")


def main() -> None:
    settings = get_settings()
    settings.ensure_dirs()
    sync_rule_catalogue()
    df, labels = generate(100_000)
    big = settings.tmp_dir / "seed"
    write_all(df, labels, big, formats=("csv",))
    seed(big / "customer_data.csv", validate=True)
    for p in big.iterdir():
        p.unlink()
    big.rmdir()
    samples = Path("/samples")
    seed(samples / "customer_data_v2_drift.csv", validate=False)
    seed(samples / "customer_data_sample.csv", validate=True)


if __name__ == "__main__":
    main()
