import asyncio
import json
import logging
import os
import random
import time
import uuid
from contextlib import asynccontextmanager

import asyncpg
import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Gauge
from pydantic import BaseModel, Field
from aiokafka import AIOKafkaProducer

from app.obs import instrument_app, request_id_var, setup_logging

DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
INVENTORY_URL = os.environ["INVENTORY_URL"]
# Per-attempt timeout. With retries, the worst case is roughly attempts x timeout.
INVENTORY_TIMEOUT = float(os.environ.get("INVENTORY_TIMEOUT_SECONDS", "1.0"))
RETRY_ATTEMPTS = int(os.environ.get("INVENTORY_RETRY_ATTEMPTS", "3"))
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX", "10"))
STREAM = "orders"

setup_logging("order-service")
log = logging.getLogger(__name__)

ORDERS = Counter("orders_total", "Order attempts by outcome", ["result"])
INVENTORY_RETRIES = Counter("inventory_call_retries_total", "Retried calls to inventory-service")
CIRCUIT_STATE = Gauge("inventory_circuit_state", "Inventory circuit: 0=closed, 1=open, 2=half-open")
OUTBOX_PENDING = Gauge("outbox_pending_events", "Events saved but not yet published to Redis")
EVENT_BACKEND = os.environ.get("EVENT_BACKEND", "redis")
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "")
EVENTS_TOPIC = os.environ.get("EVENTS_TOPIC", "orders")

producer: AIOKafkaProducer | None = None
pool: asyncpg.Pool | None = None
rds: redis.Redis | None = None
http: httpx.AsyncClient | None = None


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------
class CircuitOpenError(Exception):
    pass


class CircuitBreaker:
    """Stop calling a dependency that keeps failing, then test it again after a cool-down.

    CLOSED    : normal, calls go through, failures are counted
    OPEN      : too many failures, calls fail instantly (no waiting for timeouts)
    HALF-OPEN : cool-down over, let ONE trial call through; success closes, failure reopens
    """

    def __init__(self, failure_threshold: int = 5, reset_after_seconds: float = 10.0):
        self.failure_threshold = failure_threshold
        self.reset_after = reset_after_seconds
        self.failures = 0
        self.opened_at: float | None = None
        self.trial_in_flight = False
        CIRCUIT_STATE.set(0)

    def before_call(self) -> None:
        if self.opened_at is None:
            return  # CLOSED
        if time.monotonic() - self.opened_at < self.reset_after:
            raise CircuitOpenError()  # OPEN
        if self.trial_in_flight:
            raise CircuitOpenError()  # HALF-OPEN, someone else is testing
        self.trial_in_flight = True
        CIRCUIT_STATE.set(2)

    def record_success(self) -> None:
        if self.opened_at is not None:
            log.info("circuit closed: inventory recovered")
        self.failures = 0
        self.opened_at = None
        self.trial_in_flight = False
        CIRCUIT_STATE.set(0)

    def record_failure(self) -> None:
        self.failures += 1
        was_closed = self.opened_at is None
        self.trial_in_flight = False
        if not was_closed or self.failures >= self.failure_threshold:
            if was_closed:
                log.warning("circuit opened: inventory keeps failing",
                            extra={"fields": {"failures": self.failures}})
            self.opened_at = time.monotonic()
            CIRCUIT_STATE.set(1)


breaker = CircuitBreaker()


# ---------------------------------------------------------------------------
# Calls to inventory
# ---------------------------------------------------------------------------
class InventoryUnavailable(Exception):
    def __init__(self, reason: str):
        self.reason = reason


async def reserve_stock(reservation_id: uuid.UUID, sku: str, quantity: int) -> httpx.Response:
    """Reserve with retries (exponential backoff + jitter) behind a circuit breaker.
    Retrying is safe ONLY because /reserve is idempotent on reservation_id."""
    payload = {"reservation_id": str(reservation_id), "sku": sku, "quantity": quantity}
    headers = {"x-request-id": request_id_var.get()}
    reason = "unavailable"

    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            breaker.before_call()
        except CircuitOpenError:
            raise InventoryUnavailable("circuit_open")

        try:
            resp = await http.post("/reserve", json=payload, headers=headers)
        except httpx.TimeoutException:
            reason = "timeout"
            breaker.record_failure()
        except httpx.RequestError:
            reason = "unavailable"
            breaker.record_failure()
        else:
            if resp.status_code < 500:
                breaker.record_success()  # 409 out-of-stock means inventory is HEALTHY
                return resp
            reason = "server_error"
            breaker.record_failure()

        if attempt < RETRY_ATTEMPTS:
            INVENTORY_RETRIES.inc()
            # "Full jitter": a random wait up to 0.2s, then 0.4s. Without randomness,
            # every pod retries at the same instant and hammers inventory in waves.
            delay = random.uniform(0, 0.1 * 2 ** attempt)
            log.warning("retrying inventory call", extra={"fields": {
                "attempt": attempt, "reason": reason, "sleep_s": round(delay, 3),
            }})
            await asyncio.sleep(delay)

    raise InventoryUnavailable(reason)


async def release_stock(reservation_id: uuid.UUID) -> None:
    """Compensation: give the stock back. Best effort; idempotent on the inventory side."""
    try:
        await http.post(
            "/release",
            json={"reservation_id": str(reservation_id)},
            headers={"x-request-id": request_id_var.get()},
        )
        log.info("reservation released", extra={"fields": {"reservation_id": str(reservation_id)}})
    except httpx.HTTPError as e:
        log.error("could not release reservation: stock leaked until fixed",
                  extra={"fields": {"reservation_id": str(reservation_id), "error": repr(e)}})


async def get_producer() -> AIOKafkaProducer:
    """Start the Kafka producer lazily. If Kafka is down, this raises and the relay retries next loop."""
    global producer
    if producer is None:
        p = AIOKafkaProducer(
            bootstrap_servers=KAFKA_BOOTSTRAP,
            acks="all",                  # wait until Kafka has durably stored the event
            enable_idempotence=True,     # no duplicates from the producer's own retries
            key_serializer=str.encode,
            value_serializer=lambda v: json.dumps(v).encode(),
        )
        await p.start()
        producer = p
    return producer


async def publish_event(event: dict) -> None:
    if EVENT_BACKEND == "kafka":
        p = await get_producer()
        # Key by order_id: all events for one order go to one partition, in order
        await p.send_and_wait(EVENTS_TOPIC, value=event, key=event["order_id"])
    else:
        await rds.xadd(STREAM, event)

# ---------------------------------------------------------------------------
# Outbox relay: copies saved events into Redis in the background
# ---------------------------------------------------------------------------
async def publish_batch() -> int:
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch("""
                SELECT id, payload FROM outbox
                 WHERE published_at IS NULL
                 ORDER BY id
                 LIMIT 100
                   FOR UPDATE SKIP LOCKED
            """)
            for row in rows:
                await publish_event(json.loads(row["payload"]))
                await conn.execute("UPDATE outbox SET published_at = now() WHERE id = $1", row["id"])
    return len(rows)


async def outbox_relay() -> None:
    loops = 0
    while True:
        try:
            published = await publish_batch()
            if published:
                log.info("outbox published", extra={"fields": {"count": published}})
        except Exception as e:
            # Redis down? Rows stay unpublished; nothing is lost. Try again in 1s.
            log.warning("outbox relay failed, will retry", extra={"fields": {"error": repr(e)}})
        try:
            OUTBOX_PENDING.set(await pool.fetchval(
                "SELECT count(*) FROM outbox WHERE published_at IS NULL"
            ))
            loops += 1
            if loops % 300 == 0:  # about every 5 minutes: keep the table from growing forever
                await pool.execute("DELETE FROM outbox WHERE published_at < now() - interval '1 day'")
        except Exception:
            pass
        await asyncio.sleep(1)


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool, rds, http
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=DB_POOL_MAX)
    rds = redis.from_url(REDIS_URL, decode_responses=True)
    http = httpx.AsyncClient(base_url=INVENTORY_URL, timeout=INVENTORY_TIMEOUT)
    relay_task = asyncio.create_task(outbox_relay())
    log.info("order-service started")
    yield
    relay_task.cancel()
    if producer is not None:
        await producer.stop()
    await http.aclose()
    await rds.aclose()
    await pool.close()


app = FastAPI(title="order-service", lifespan=lifespan)
instrument_app(app)


class OrderRequest(BaseModel):
    sku: str
    quantity: int = Field(gt=0)


def replay(row) -> JSONResponse:
    """Return a previously created order, exactly like the first time."""
    body = {"id": str(row["id"]), "sku": row["sku"], "quantity": row["quantity"], "status": row["status"]}
    return JSONResponse(status_code=201, content=body, headers={"Idempotent-Replayed": "true"})


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/readyz")
async def readyz():
    # Redis is no longer checked: with the outbox, checkout works even when Redis is down
    try:
        await pool.fetchval("SELECT 1")
    except Exception:
        raise HTTPException(503, "database unavailable")
    return {"status": "ready"}


@app.post("/orders", status_code=201)
async def create_order(req: OrderRequest, idempotency_key: str | None = Header(default=None)):
    # 1. Same Idempotency-Key as before? Return the original order, don't buy again.
    if idempotency_key:
        existing = await pool.fetchrow(
            "SELECT * FROM orders WHERE idempotency_key = $1", idempotency_key
        )
        if existing:
            ORDERS.labels("replayed").inc()
            return replay(existing)

    order_id = uuid.uuid4()

    # 2. Reserve stock (retries + circuit breaker inside)
    try:
        resp = await reserve_stock(order_id, req.sku, req.quantity)
    except InventoryUnavailable as e:
        ORDERS.labels(f"inventory_{e.reason}").inc()
        log.warning("inventory unavailable", extra={"fields": {"reason": e.reason}})
        if e.reason in ("timeout", "server_error"):
            # The reservation MIGHT have succeeded before the failure. Undo it to be safe.
            await release_stock(order_id)
        raise HTTPException(503, f"inventory unavailable ({e.reason})")

    if resp.status_code == 409:
        ORDERS.labels("out_of_stock").inc()
        raise HTTPException(409, "out of stock")
    if resp.status_code != 200:
        ORDERS.labels("inventory_error").inc()
        log.error("unexpected inventory response",
                  extra={"fields": {"inventory_status": resp.status_code}})
        raise HTTPException(502, "inventory service error")

    # 3. Save the order AND its event in ONE transaction: both commit or neither
    event = {
        "order_id": str(order_id),
        "sku": req.sku,
        "quantity": str(req.quantity),
        "request_id": request_id_var.get(),
    }
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO orders (id, sku, quantity, status, idempotency_key)
                       VALUES ($1, $2, $3, 'CONFIRMED', $4)""",
                    order_id, req.sku, req.quantity, idempotency_key,
                )
                await conn.execute(
                    "INSERT INTO outbox (payload) VALUES ($1::jsonb)", json.dumps(event)
                )
    except asyncpg.UniqueViolationError:
        # Two requests with the same key raced, and the other one saved first.
        # Undo OUR reservation and return THEIR order.
        await release_stock(order_id)
        existing = await pool.fetchrow(
            "SELECT * FROM orders WHERE idempotency_key = $1", idempotency_key
        )
        ORDERS.labels("replayed").inc()
        return replay(existing)
    except Exception:
        # Saving failed after stock was reserved: give the stock back (compensation)
        await release_stock(order_id)
        ORDERS.labels("save_failed").inc()
        raise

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