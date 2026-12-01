import json
import logging
import os
import signal

from confluent_kafka import Consumer
from prometheus_client import Counter, start_http_server

from app.obs import setup_logging

KAFKA_BOOTSTRAP = os.environ["KAFKA_BOOTSTRAP"]
EVENTS_TOPIC = os.environ.get("EVENTS_TOPIC", "orders")
GROUP = os.environ.get("ANALYTICS_GROUP", "analytics")
CONSUMER = os.environ.get("HOSTNAME", "analytics-1")
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9100"))

setup_logging("analytics-worker")
log = logging.getLogger(__name__)

ORDERS_SEEN = Counter("analytics_orders_total", "Orders counted by analytics", ["sku"])
UNITS_SEEN = Counter("analytics_units_total", "Units counted by analytics", ["sku"])

running = True


def handle_shutdown(signum, frame):
    global running
    running = False


signal.signal(signal.SIGTERM, handle_shutdown)
signal.signal(signal.SIGINT, handle_shutdown)


def main() -> None:
    start_http_server(METRICS_PORT)
    consumer = Consumer({
        "bootstrap.servers": KAFKA_BOOTSTRAP,
        "group.id": GROUP,
        "client.id": CONSUMER,
        "auto.offset.reset": "earliest",
    })
    consumer.subscribe([EVENTS_TOPIC])
    log.info("analytics consuming", extra={"fields": {"topic": EVENTS_TOPIC, "group": GROUP}})
    try:
        while running:
            msg = consumer.poll(1.0)
            if msg is None or msg.error():
                continue
            try:
                event = json.loads(msg.value())
                ORDERS_SEEN.labels(event["sku"]).inc()
                UNITS_SEEN.labels(event["sku"]).inc(int(event["quantity"]))
            except (ValueError, KeyError):
                log.warning("skipping malformed event", extra={"fields": {"offset": msg.offset()}})
    finally:
        consumer.close()
    log.info("analytics stopped cleanly")


if __name__ == "__main__":
    main()