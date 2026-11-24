import asyncio
import logging
import os
import random
import uuid
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter
from pydantic import BaseModel, Field

from app.obs import instrument_app, setup_logging

DATABASE_URL = os.environ["DATABASE_URL"]
SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "false").lower() == "true"
# Fault injection for experiments. Both are 0 normally.
ARTIFICIAL_DELAY_MS = int(os.environ.get("ARTIFICIAL_DELAY_MS", "0"))
FAULT_AFTER_COMMIT_RATE = float(os.environ.get("FAULT_AFTER_COMMIT_RATE", "0"))
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX", "10"))

setup_logging("inventory-service")
log = logging.getLogger(__name__)

RESERVATIONS = Counter("inventory_reservations_total", "Stock reservation attempts", ["result"])
RELEASES = Counter("inventory_releases_total", "Reservation release attempts", ["result"])

pool: asyncpg.Pool | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=DB_POOL_MAX)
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
    # Optional for backward compatibility: during a rolling deploy, OLD order-service
    # pods (which don't send it) are still running. Requiring it would break them.
    reservation_id: str | None = None


class ReleaseRequest(BaseModel):
    reservation_id: str


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "inventory","deployed_by":"ArgoCD"}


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

    reservation_id = req.reservation_id or str(uuid.uuid4())

    async with pool.acquire() as conn:
        async with conn.transaction():
            # Record the reservation FIRST. If this ID already exists, it's a retry.
            inserted = await conn.fetchval(
                """
                INSERT INTO reservations (id, sku, quantity, status)
                VALUES ($1, $2, $3, 'RESERVED')
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """,
                reservation_id, req.sku, req.quantity,
            )
            if inserted is None:
                status = await conn.fetchval(
                    "SELECT status FROM reservations WHERE id = $1", reservation_id
                )
                if status == "RELEASED":
                    raise HTTPException(409, "reservation was already released")
                # Already done: return success WITHOUT touching stock again
                RESERVATIONS.labels("replayed").inc()
                log.info("reservation replayed", extra={"fields": {"reservation_id": reservation_id}})
                return {"reservation_id": reservation_id, "replayed": True}

            remaining = await conn.fetchval(
                """
                UPDATE stock SET quantity = quantity - $2
                 WHERE sku = $1 AND quantity >= $2
             RETURNING quantity
                """,
                req.sku, req.quantity,
            )
            if remaining is None:
                RESERVATIONS.labels("rejected").inc()
                # Raising inside the transaction rolls back the INSERT above
                raise HTTPException(409, "insufficient stock or unknown sku")

    RESERVATIONS.labels("success").inc()
    log.info("reserved", extra={"fields": {
        "reservation_id": reservation_id, "sku": req.sku,
        "quantity": req.quantity, "remaining": remaining,
    }})

    if FAULT_AFTER_COMMIT_RATE and random.random() < FAULT_AFTER_COMMIT_RATE:
        # Fault injection: the work is DONE and committed, but the caller sees an error.
        # To the caller, this is exactly what a lost response looks like.
        raise HTTPException(503, "injected fault after commit")

    return {"reservation_id": reservation_id, "remaining": remaining}


@app.post("/release")
async def release(req: ReleaseRequest):
    """Give reserved stock back. Idempotent: releasing twice is a no-op."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE reservations SET status = 'RELEASED'
                 WHERE id = $1 AND status = 'RESERVED'
             RETURNING sku, quantity
                """,
                req.reservation_id,
            )
            if row is None:
                RELEASES.labels("noop").inc()
                return {"reservation_id": req.reservation_id, "released": False}
            await conn.execute(
                "UPDATE stock SET quantity = quantity + $2 WHERE sku = $1",
                row["sku"], row["quantity"],
            )

    RELEASES.labels("released").inc()
    log.info("reservation released", extra={"fields": {"reservation_id": req.reservation_id}})
    return {"reservation_id": req.reservation_id, "released": True}