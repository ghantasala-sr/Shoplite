import asyncio
import logging
import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter
from pydantic import BaseModel, Field

from app.obs import instrument_app, setup_logging

DATABASE_URL = os.environ["DATABASE_URL"]
SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "false").lower() == "true"
# Fault injection for experiments: artificial delay on /reserve. Always 0 normally.
ARTIFICIAL_DELAY_MS = int(os.environ.get("ARTIFICIAL_DELAY_MS", "0"))

setup_logging("inventory-service")
log = logging.getLogger(__name__)

# Business metric: how many reservations succeed vs get rejected
RESERVATIONS = Counter("inventory_reservations_total", "Stock reservation attempts", ["result"])

pool: asyncpg.Pool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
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
instrument_app(app)


class ReserveRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "inventory"}


@app.get("/readyz")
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
    if ARTIFICIAL_DELAY_MS:
        await asyncio.sleep(ARTIFICIAL_DELAY_MS / 1000)

    row = await pool.fetchrow(
        """
        UPDATE stock SET quantity = quantity - $2
         WHERE sku = $1 AND quantity >= $2
     RETURNING quantity
        """,
        req.sku, req.quantity,
    )
    if row is None:
        RESERVATIONS.labels("rejected").inc()
        raise HTTPException(409, "insufficient stock or unknown sku")

    RESERVATIONS.labels("success").inc()
    log.info("reserved", extra={"fields": {
        "sku": req.sku, "quantity": req.quantity, "remaining": row["quantity"],
    }})
    return {"sku": req.sku, "remaining": row["quantity"]}