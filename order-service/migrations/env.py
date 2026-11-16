import os

from alembic import context
from sqlalchemy import create_engine

# Same DATABASE_URL the app uses, switched to the sync psycopg driver for Alembic
url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)


def run_migrations() -> None:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()