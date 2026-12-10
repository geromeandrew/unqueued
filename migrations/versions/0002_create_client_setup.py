"""Store one active Client setup per installation."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_setup",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("setup", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("id = 1", name="client_setup_singleton_check"),
    )
    op.execute("ALTER TABLE client_setup ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("client_setup")
