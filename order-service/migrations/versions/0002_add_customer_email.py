"""add customer_email to orders"""
from alembic import op # type: ignore

revision = "0002"
down_revision = "0001"   # builds on the previous migration
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULLABLE on purpose: old code that doesn't know this column keeps working
    op.execute("ALTER TABLE orders ADD COLUMN customer_email TEXT")


def downgrade() -> None:
    op.execute("ALTER TABLE orders DROP COLUMN customer_email")