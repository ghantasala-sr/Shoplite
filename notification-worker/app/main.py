import logging
import os
import signal
import time
import json

import redis
from prometheus_client import Counter, Gauge, Histogram, start_http_server
from confluent_kafka import Consumer

from app.obs import request_id_var, setup_logging

REDIS_URL = os.environ["REDIS_URL"]
STREAM = "orders"
GROUP = "notifications"
CONSUMER = os.environ.get("HOSTNAME", "worker-1")
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))
# How long the "email provider" takes. Experiments raise this to simulate a slow provider.
SEND_DELAY_SECONDS = int(os.environ.get("SEND_DELAY_MS", "50")) / 1000

EVENT_BACKEND = os.environ.get("EVENT_BACKEND", "redis")
KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP", "")
EVENTS_TOPIC = os.environ.get("EVENTS_TOPIC", "orders")
NOTIFY_GROUP = os.environ.get("NOTIFY_GROUP", "notifications")

setup_logging("notification-worker")
log = logging.getLogger(__name__)

NOTIFICATIONS = Counter("notifications_total", "Notifications processed", ["result"])
SEND_SECONDS = Histogram("notification_send_seconds", "Time to send one notification")
STREAM_LAG = Gauge("notification_stream_lag", "Events not yet delivered to the consumer group")
REDIS_UP = Gauge("notification_redis_up", "1 if the worker can reach Redis, else 0")
running = True



def handle_shutdown(signum, frame):
    global running
    log.info("shutdown signal received, finishing current batch", extra={"fields": {"signal": signum}})
    running = False


signal.signal(signal.SIGTERM, handle_shutdown)
signal.signal(signal.SIGINT, handle_shutdown)


def send_notification(r: redis.Redis, fields: dict) -> None:
    request_id_var.set(fields.get("request_id", "-"))
    order_id = fields["order_id"]
    key = f"notified:{order_id}"

    if r.exists(key):  # idempotency: never notify the same order twice
        NOTIFICATIONS.labels("duplicate_skipped").inc()
        log.info("duplicate skipped", extra={"fields": {"order_id": order_id}})
        return

    with SEND_SECONDS.time():
        time.sleep(SEND_DELAY_SECONDS)  # pretend to call an email provider

    r.set(key, "1", ex=7 * 24 * 3600)
    NOTIFICATIONS.labels("sent").inc()
    log.info("email sent", extra={"fields": {
        "order_id": order_id, "sku": fields["sku"], "quantity": fields["quantity"],
    }})


def process(r: redis.Redis, messages) -> None:
    for msg_id, fields in messages:
        send_notification(r, fields)
        r.xack(STREAM, GROUP, msg_id)  # ack only after success


def update_lag(r: redis.Redis) -> None:
    try:
        for group in r.xinfo_groups(STREAM):
            if group["name"] == GROUP and group.get("lag") is not None:
                STREAM_LAG.set(group["lag"])
    except redis.exceptions.ResponseError:
        pass

def ensure_group(r: redis.Redis) -> None:
    try:
        r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        log.info("created consumer group")
    except redis.exceptions.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise


def connect_with_retry() -> redis.Redis:
    """Keep trying to reach Redis with exponential backoff, instead of crashing."""
    delay = 0.5
    while running:
        try:
            r = redis.from_url(REDIS_URL, decode_responses=True)
            r.ping()
            REDIS_UP.set(1)
            return r
        except redis.exceptions.ConnectionError as e:
            REDIS_UP.set(0)
            log.warning("redis unreachable, retrying",
                        extra={"fields": {"error": repr(e), "retry_in_s": delay}})
            time.sleep(delay)
            delay = min(delay * 2, 10)
    raise SystemExit(0)

def run_kafka(r: redis.Redis) -> None:
    """Consume order events from Kafka. Redis is still used for the idempotency keys."""
    consumer = Consumer({
        "bootstrap.servers": KAFKA_BOOTSTRAP,
        "group.id": NOTIFY_GROUP,
        "client.id": CONSUMER,
        "enable.auto.commit": False,      # commit only after the email is sent
        "auto.offset.reset": "earliest",  # a brand-new group starts from the oldest event
    })
    consumer.subscribe([EVENTS_TOPIC])
    log.info("worker consuming from kafka", extra={"fields": {"topic": EVENTS_TOPIC, "group": NOTIFY_GROUP}})
    try:
        while running:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                log.warning("kafka error", extra={"fields": {"error": str(msg.error())}})
                continue
            try:
                fields = json.loads(msg.value())
                send_notification(r, fields)
            except (ValueError, KeyError) as e:
                # A malformed event: log it and move on instead of blocking the partition forever
                log.error("skipping malformed event", extra={"fields": {"error": repr(e), "offset": msg.offset()}})
            consumer.commit(message=msg, asynchronous=False)  # at-least-once
    finally:
        consumer.close()  # leave the group cleanly so partitions are reassigned quickly
    log.info("worker stopped cleanly")


def main() -> None:
    start_http_server(METRICS_PORT)
    r = connect_with_retry()
    if EVENT_BACKEND == "kafka":
        run_kafka(r)
        return
    ensure_group(r)

    # Retry my own pending messages from before a restart
    resp = r.xreadgroup(GROUP, CONSUMER, {STREAM: "0"}, count=100)
    for _stream, messages in resp or []:
        if messages:
            log.info("retrying pending messages", extra={"fields": {"count": len(messages)}})
            process(r, messages)

    log.info("worker listening", extra={"fields": {"consumer": CONSUMER}})
    delay = 0.5
    while running:
        try:
            update_lag(r)
            _next, claimed, *_ = r.xautoclaim(STREAM, GROUP, CONSUMER, min_idle_time=60_000, count=10)
            if claimed:
                log.info("claimed stuck messages", extra={"fields": {"count": len(claimed)}})
                process(r, claimed)
            resp = r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=10, block=5000)
            for _stream, messages in resp or []:
                process(r, messages)
            REDIS_UP.set(1)
            delay = 0.5
        except redis.exceptions.ConnectionError as e:
            REDIS_UP.set(0)
            log.warning("lost redis connection, retrying",
                        extra={"fields": {"error": repr(e), "retry_in_s": delay}})
            time.sleep(delay)
            delay = min(delay * 2, 10)
        except redis.exceptions.ResponseError as e:
            if "NOGROUP" in str(e):  # Redis came back without our group: recreate it
                ensure_group(r)
            else:
                raise

    log.info("worker stopped cleanly")


if __name__ == "__main__":
    main()