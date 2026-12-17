"""owner column for per-visitor isolation in the public demo

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = (
    "datasets",
    "profiling_jobs",
    "validation_jobs",
    "schema_baselines",
    "processing_jobs",
    "processing_artifacts",
)


def upgrade() -> None:
    for t in TABLES:
        op.add_column(t, sa.Column("owner", sa.String(64), nullable=True))
        op.create_index(f"ix_{t}_owner", t, ["owner"])
    # Two visitors may use the same baseline name, so versions are unique per owner (NULLs compare equal).
    op.drop_constraint("uq_baseline_version", "schema_baselines", type_="unique")
    op.create_unique_constraint(
        "uq_baseline_version",
        "schema_baselines",
        ["dataset_name", "version", "owner"],
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_constraint("uq_baseline_version", "schema_baselines", type_="unique")
    for t in reversed(TABLES):
        op.drop_index(f"ix_{t}_owner", t)
        op.drop_column(t, "owner")
    op.create_unique_constraint("uq_baseline_version", "schema_baselines", ["dataset_name", "version"])
