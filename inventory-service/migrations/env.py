import os

from alembic import context 
from sqlalchemy import create_engine, text

from logging.config import fileConfig

fileConfig(context.config.config_file_name)

url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)

# Any fixed number works, as long as every migrator for this database uses the same one.
MIGRATION_LOCK_ID = 727274


def run_migrations() -> None:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            # 3 replicas = 3 init containers starting at once. This lock makes them
            # take turns: the first one migrates, the others then see "already at head".
            # The lock is released automatically when the transaction commits.
            connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            context.run_migrations()


run_migrations()