import logging
import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

# Config from environment. os.environ[...] crashes at startup if missing (fail fast).
DATABASE_URL = os.environ["DATABASE_URL"]
# Demo data: ON locally and in staging, NEVER in production
SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "false").lower() == "true"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s inventory-service %(message)s",
)
log = logging.getLogger(__name__)

pool: asyncpg.Pool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    # Schema is now owned by Alembic migrations, not by the app.
    if SEED_DEMO_DATA:
        await pool.execute("""
            INSERT INTO stock (sku, quantity)
            VALUES ('BOOK-1', 100), ('MUG-1', 50)
            ON CONFLICT (sku) DO NOTHING
        """)
        log.info("seeded demo data")
    log.info("inventory-service started")
    yield
    await pool.close()


app = FastAPI(title="inventory-service", lifespan=lifespan)


class ReserveRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


@app.get("/healthz")  # LIVENESS: is the process alive? No dependency checks.
async def healthz():
    return {"status": "ok","service": "inventory"}


@app.get("/readyz")  # READINESS: can I serve traffic? Checks my own database.
async def readyz():
    try:
        await pool.fetchval("SELECT 1")
    except Exception:
        raise HTTPException(503, "database unavailable")
    return {"status": "ready"}


@app.get("/stock/{sku}")
async def get_stock(sku: str):
    row = await pool.fetchrow("SELECT sku, quantity FROM stock WHERE sku = $1", sku)
    if row is None:
        raise HTTPException(404, "unknown sku")
    return dict(row)


@app.post("/reserve")
async def reserve(req: ReserveRequest):
    # Check and decrement in ONE atomic statement, so it never oversells under concurrency.
    row = await pool.fetchrow(
        """
        UPDATE stock SET quantity = quantity - $2
         WHERE sku = $1 AND quantity >= $2
     RETURNING quantity
        """,
        req.sku, req.quantity,
    )
    if row is None:
        raise HTTPException(409, "insufficient stock or unknown sku")
    log.info("reserved sku=%s qty=%s remaining=%s", req.sku, req.quantity, row["quantity"])
    return {"sku": req.sku, "remaining": row["quantity"]}