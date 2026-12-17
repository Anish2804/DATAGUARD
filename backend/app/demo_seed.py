"""Migrate the demo database and add the shared samples once. Safe to run again: python -m app.demo_seed"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.models import Dataset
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
    command.upgrade(Config("alembic.ini"), "head")
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(Dataset).where(Dataset.owner.is_(None))):
            print("samples already present")
            return
    settings = get_settings()
    settings.max_upload_bytes = max(settings.max_upload_bytes, 12_000_000)  # the 100,000-record sample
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
