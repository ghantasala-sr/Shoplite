import logging
import os
import signal
import time

import redis
from prometheus_client import Counter, Gauge, Histogram, start_http_server

from app.obs import request_id_var, setup_logging

REDIS_URL = os.environ["REDIS_URL"]
STREAM = "orders"
GROUP = "notifications"
CONSUMER = os.environ.get("HOSTNAME", "worker-1")
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))
# How long the "email provider" takes. Experiments raise this to simulate a slow provider.
SEND_DELAY_SECONDS = int(os.environ.get("SEND_DELAY_MS", "50")) / 1000

setup_logging("notification-worker")
log = logging.getLogger(__name__)

NOTIFICATIONS = Counter("notifications_total", "Notifications processed", ["result"])
SEND_SECONDS = Histogram("notification_send_seconds", "Time to send one notification")
STREAM_LAG = Gauge("notification_stream_lag", "Events not yet delivered to the consumer group")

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


def main() -> None:
    start_http_server(METRICS_PORT)  # serves /metrics for Prometheus
    r = redis.from_url(REDIS_URL, decode_responses=True)
    try:
        r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        log.info("created consumer group")
    except redis.exceptions.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise

    # Retry my own pending messages from before a restart
    resp = r.xreadgroup(GROUP, CONSUMER, {STREAM: "0"}, count=100)
    for _stream, messages in resp or []:
        if messages:
            log.info("retrying pending messages", extra={"fields": {"count": len(messages)}})
            process(r, messages)

    log.info("worker listening", extra={"fields": {"consumer": CONSUMER}})
    while running:
        update_lag(r)

        # Claim messages stuck for >60s with workers that died
        _next, claimed, *_ = r.xautoclaim(STREAM, GROUP, CONSUMER, min_idle_time=60_000, count=10)
        if claimed:
            log.info("claimed stuck messages", extra={"fields": {"count": len(claimed)}})
            process(r, claimed)

        resp = r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=10, block=5000)
        for _stream, messages in resp or []:
            process(r, messages)

    log.info("worker stopped cleanly")


if __name__ == "__main__":
    main()