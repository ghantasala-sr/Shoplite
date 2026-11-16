import logging
import os
import uuid
from contextlib import asynccontextmanager

import asyncpg
import httpx
import redis.asyncio as redis
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
INVENTORY_URL = os.environ["INVENTORY_URL"]
# Every network call needs a timeout. Without one, a slow dependency hangs YOU too.
INVENTORY_TIMEOUT = float(os.environ.get("INVENTORY_TIMEOUT_SECONDS", "2.0"))
STREAM = "orders"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s order-service %(message)s",
)
log = logging.getLogger(__name__)

pool: asyncpg.Pool | None = None
rds: redis.Redis | None = None
http: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool, rds, http
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    rds = redis.from_url(REDIS_URL, decode_responses=True)
    # One shared HTTP client = connection reuse (much faster than a new client per request)
    http = httpx.AsyncClient(base_url=INVENTORY_URL, timeout=INVENTORY_TIMEOUT)
    log.info("order-service started")
    yield
    await http.aclose()
    await rds.aclose()
    await pool.close()


app = FastAPI(title="order-service", lifespan=lifespan)


class OrderRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/readyz")
async def readyz():
    # Check only MY dependencies (my DB, my Redis), NOT inventory-service.
    # If every service's readiness checked every downstream service,
    # one sick service would mark the whole platform "not ready". That's a cascading failure.
    try:
        await pool.fetchval("SELECT 1")
        await rds.ping()
    except Exception:
        raise HTTPException(503, "dependency unavailable")
    return {"status": "ready"}


@app.post("/orders", status_code=201)
async def create_order(req: OrderRequest):
    # 1. Reserve stock (synchronous call to another service)
    try:
        resp = await http.post("/reserve", json=req.model_dump())
    except httpx.TimeoutException:
        log.warning("inventory timed out sku=%s", req.sku)
        raise HTTPException(503, "inventory service timed out")
    except httpx.RequestError as e:
        log.warning("inventory unreachable: %s", e)
        raise HTTPException(503, "inventory service unavailable")

    if resp.status_code == 409:
        raise HTTPException(409, "out of stock")
    if resp.status_code != 200:
        log.error("unexpected inventory response %s: %s", resp.status_code, resp.text)
        raise HTTPException(502, "inventory service error")

    # 2. Save the order in MY database
    order_id = uuid.uuid4()
    await pool.execute(
        "INSERT INTO orders (id, sku, quantity, status) VALUES ($1, $2, $3, 'CONFIRMED')",
        order_id, req.sku, req.quantity,
    )

    # 3. Publish an event. Whoever cares (notifications, analytics) consumes it later.
    # Known gap: if we crash between step 2 and 3, the event is lost.
    # That's the "dual write problem"; we fix it later with the Outbox pattern.
    await rds.xadd(STREAM, {"order_id": str(order_id), "sku": req.sku, "quantity": str(req.quantity)})

    log.info("order created id=%s sku=%s qty=%s", order_id, req.sku, req.quantity)
    return {"id": str(order_id), "sku": req.sku, "quantity": req.quantity, "status": "CONFIRMED"}


@app.get("/orders/{order_id}")
async def get_order(order_id: uuid.UUID):
    row = await pool.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if row is None:
        raise HTTPException(404, "order not found")
    return dict(row)