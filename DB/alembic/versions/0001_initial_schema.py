"""initial schema — robots, missions, robot_state, sensors, sensor_readings,
observations, resources, ai_models, ai_predictions, decisions, messages,
robot_latest_state view

Revision ID: 0001
Revises:
Create Date: 2026-08-22

Source of truth for this migration's DDL is DB/DB.sql (design record:
DB/docs/schema.md) — it's executed verbatim here rather than duplicated, so
the standalone-psql path and the Alembic path can never drift apart. Any
future schema change should still go through `alembic revision` as normal;
only this bootstrap migration reuses DB.sql wholesale.
"""

from pathlib import Path
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DB_SQL_PATH = Path(__file__).resolve().parent.parent.parent / "DB.sql"


def _load_schema_sql() -> str:
    sql = _DB_SQL_PATH.read_text(encoding="utf-8")
    # DB.sql wraps itself in BEGIN/COMMIT so it's safe to run standalone via
    # `psql -f`. Alembic already manages the transaction for this migration,
    # so strip those two lines rather than nesting/ending a transaction
    # Alembic doesn't know about.
    lines = [
        line
        for line in sql.splitlines()
        if line.strip() not in ("BEGIN;", "COMMIT;")
    ]
    return "\n".join(lines)


def upgrade() -> None:
    op.execute(_load_schema_sql())


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS robot_latest_state")
    op.execute("DROP TABLE IF EXISTS messages CASCADE")
    op.execute("DROP TABLE IF EXISTS decisions CASCADE")
    op.execute("DROP TABLE IF EXISTS ai_predictions CASCADE")
    op.execute("DROP TABLE IF EXISTS ai_models CASCADE")
    op.execute("DROP TABLE IF EXISTS resources CASCADE")
    op.execute("DROP TABLE IF EXISTS observations CASCADE")
    op.execute("DROP TABLE IF EXISTS sensor_readings CASCADE")
    op.execute("DROP TABLE IF EXISTS sensors CASCADE")
    op.execute("DROP TABLE IF EXISTS robot_state CASCADE")
    op.execute("DROP TABLE IF EXISTS missions CASCADE")
    op.execute("DROP TABLE IF EXISTS robots CASCADE")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at CASCADE")
    # Extensions (timescaledb, postgis) are intentionally left installed —
    # other databases on the same instance may depend on them.
