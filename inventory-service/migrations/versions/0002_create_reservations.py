"""create reservations table"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE reservations (
            id         TEXT PRIMARY KEY,        -- the order ID: makes reserve idempotent
            sku        TEXT NOT NULL,
            quantity   INT  NOT NULL,
            status     TEXT NOT NULL,           -- RESERVED or RELEASED
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE reservations")