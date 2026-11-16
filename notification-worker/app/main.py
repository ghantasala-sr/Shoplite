import logging
import os
import signal
import time

import redis

REDIS_URL = os.environ["REDIS_URL"]
STREAM = "orders"
GROUP = "notifications"                            # consumer group = a team of workers sharing the load
CONSUMER = os.environ.get("HOSTNAME", "worker-1")  # unique name per worker instance

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s notification-worker %(message)s",
)
log = logging.getLogger(__name__)

running = True


def handle_shutdown(signum, frame):
    # Graceful shutdown: on deploy, Docker/K8s sends SIGTERM. We finish the
    # current batch instead of dying mid-message.
    global running
    log.info("received signal %s, finishing current batch then exiting", signum)
    running = False


signal.signal(signal.SIGTERM, handle_shutdown)
signal.signal(signal.SIGINT, handle_shutdown)


def send_notification(fields: dict) -> None:
    time.sleep(0.2)  # pretend to call an email provider
    log.info("EMAIL SENT: order %s confirmed (%s x%s)",
             fields["order_id"], fields["sku"], fields["quantity"])


def main() -> None:
    r = redis.from_url(REDIS_URL, decode_responses=True)
    try:
        # id="0" means a brand-new group also processes events that already exist
        r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        log.info("created consumer group %s", GROUP)
    except redis.exceptions.ResponseError as e:
        if "BUSYGROUP" not in str(e):  # group already exists, which is fine
            raise

    log.info("worker %s listening on stream '%s'", CONSUMER, STREAM)
    while running:
        # ">" = give me messages never delivered to anyone in this group.
        # block=5000 = wait up to 5s for new messages (no busy-looping).
        resp = r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=10, block=5000)
        for _stream, messages in resp or []:
            for msg_id, fields in messages:
                send_notification(fields)
                # ACK only AFTER success. If we crash before this, the message
                # stays "pending" and can be retried. That's at-least-once delivery.
                r.xack(STREAM, GROUP, msg_id)

    log.info("worker stopped cleanly")


if __name__ == "__main__":
    main()