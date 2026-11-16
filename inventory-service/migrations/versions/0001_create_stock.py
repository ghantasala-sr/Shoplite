"""create stock table"""
from alembic import op

revision = "0001"
down_revision = None   # first migration, nothing before it
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE stock (
            sku      TEXT PRIMARY KEY,
            quantity INT  NOT NULL CHECK (quantity >= 0)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE stock")