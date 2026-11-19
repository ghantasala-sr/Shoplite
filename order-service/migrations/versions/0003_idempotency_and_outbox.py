"""idempotency keys on orders, and the transactional outbox"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable + unique: old pods (no key) keep working during the rollout
    op.execute("ALTER TABLE orders ADD COLUMN idempotency_key TEXT UNIQUE")
    op.execute("""
        CREATE TABLE outbox (
            id           BIGSERIAL PRIMARY KEY,
            payload      JSONB NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            published_at TIMESTAMPTZ
        )
    """)
    # Small index covering only unpublished rows, so the relay's query stays fast
    op.execute("CREATE INDEX outbox_unpublished ON outbox (id) WHERE published_at IS NULL")


def downgrade() -> None:
    op.execute("DROP TABLE outbox")
    op.execute("ALTER TABLE orders DROP COLUMN idempotency_key")