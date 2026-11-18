import logging
import os
import uuid
from contextlib import asynccontextmanager

import asyncpg
import httpx
import redis.asyncio as redis
from fastapi import FastAPI, HTTPException
from prometheus_client import Counter
from pydantic import BaseModel, Field

from app.obs import instrument_app, request_id_var, setup_logging

DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
INVENTORY_URL = os.environ["INVENTORY_URL"]
INVENTORY_TIMEOUT = float(os.environ.get("INVENTORY_TIMEOUT_SECONDS", "2.0"))
STREAM = "orders"

setup_logging("order-service")
log = logging.getLogger(__name__)

# Business metric: every order attempt, labelled by what happened
ORDERS = Counter("orders_total", "Order attempts by outcome", ["result"])

pool: asyncpg.Pool | None = None
rds: redis.Redis | None = None
http: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool, rds, http
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    rds = redis.from_url(REDIS_URL, decode_responses=True)
    http = httpx.AsyncClient(base_url=INVENTORY_URL, timeout=INVENTORY_TIMEOUT)
    log.info("order-service started")
    yield
    await http.aclose()
    await rds.aclose()
    await pool.close()


app = FastAPI(title="order-service", lifespan=lifespan)
instrument_app(app)


class OrderRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/readyz")
async def readyz():
    try:
        await pool.fetchval("SELECT 1")
        await rds.ping()
    except Exception:
        raise HTTPException(503, "dependency unavailable")
    return {"status": "ready"}


@app.post("/orders", status_code=201)
async def create_order(req: OrderRequest):
    rid = request_id_var.get()

    # 1. Reserve stock, passing our request ID along so inventory logs it too
    try:
        resp = await http.post(
            "/reserve", json=req.model_dump(), headers={"x-request-id": rid}
        )
    except httpx.TimeoutException:
        ORDERS.labels("inventory_timeout").inc()
        log.warning("inventory timed out", extra={"fields": {"sku": req.sku}})
        raise HTTPException(503, "inventory service timed out")
    except httpx.RequestError as e:
        ORDERS.labels("inventory_unavailable").inc()
        log.warning("inventory unreachable", extra={"fields": {"error": repr(e)}})
        raise HTTPException(503, "inventory service unavailable")

    if resp.status_code == 409:
        ORDERS.labels("out_of_stock").inc()
        raise HTTPException(409, "out of stock")
    if resp.status_code != 200:
        ORDERS.labels("inventory_error").inc()
        log.error("unexpected inventory response", extra={"fields": {"inventory_status": resp.status_code}})
        raise HTTPException(502, "inventory service error")

    # 2. Save the order
    order_id = uuid.uuid4()
    await pool.execute(
        "INSERT INTO orders (id, sku, quantity, status) VALUES ($1, $2, $3, 'CONFIRMED')",
        order_id, req.sku, req.quantity,
    )

    # 3. Publish the event, carrying the request ID to the worker
    await rds.xadd(STREAM, {
        "order_id": str(order_id),
        "sku": req.sku,
        "quantity": str(req.quantity),
        "request_id": rid,
    })

    ORDERS.labels("created").inc()
    log.info("order created", extra={"fields": {
        "order_id": str(order_id), "sku": req.sku, "quantity": req.quantity,
    }})
    return {"id": str(order_id), "sku": req.sku, "quantity": req.quantity, "status": "CONFIRMED"}


@app.get("/orders/{order_id}")
async def get_order(order_id: uuid.UUID):
    row = await pool.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if row is None:
        raise HTTPException(404, "order not found")
    return dict(row)