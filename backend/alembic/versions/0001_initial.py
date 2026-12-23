"""Initial schema with row-level security."""
from pathlib import Path

from alembic import op
from psycopg import sql

from app.config import settings

revision = "0001"
down_revision = None


def upgrade():
    conn = op.get_bind()
    raw = conn.connection.cursor()
    raw.execute("SELECT 1 FROM pg_roles WHERE rolname = 'falcon_app'")
    verb = "ALTER" if raw.fetchone() else "CREATE"
    # The app role is not a superuser and owns no tables, so RLS applies to it.
    raw.execute(sql.SQL(verb + " ROLE falcon_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
        sql.Literal(settings.app_db_password)))
    raw.execute((Path(__file__).parents[1] / "sql" / "0001_initial.sql").read_text("utf-8"))


def downgrade():
    raise NotImplementedError("The initial migration is not reversible")
