"""Observability helpers: JSON logs, request IDs, Prometheus metrics."""
import contextvars
import json
import logging
import os
import sys
import time
import uuid

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

# The current request's ID. contextvars keep concurrent async requests separate.
request_id_var = contextvars.ContextVar("request_id", default="-")

# --- HTTP metrics (the "golden signals": traffic, errors, latency) ---
HTTP_REQUESTS = Counter(
    "http_requests_total", "HTTP requests handled", ["method", "path", "status"]
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds", "HTTP request duration", ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)

# Probes and scrapes happen every few seconds; they'd drown out real traffic
SKIP_PATHS = {"/healthz", "/readyz", "/metrics"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str):
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "service": self.service,
            "request_id": request_id_var.get(),
            "msg": record.getMessage(),
        }
        # Structured extras: log.info("x", extra={"fields": {"k": "v"}})
        fields = getattr(record, "fields", None)
        if fields:
            entry.update(fields)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def setup_logging(service: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
    # Send uvicorn's own logs through our JSON format
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    # We log every request ourselves (with request_id), so disable uvicorn's version
    logging.getLogger("uvicorn.access").disabled = True


def instrument_app(app) -> None:
    """Add /metrics, request IDs, per-request logs and metrics to a FastAPI app."""
    from fastapi import Response  # imported here so the worker (no FastAPI) can share this file

    log = logging.getLogger("http")

    @app.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.middleware("http")
    async def observe(request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["x-request-id"] = rid
            return response
        finally:
            duration = time.perf_counter() - start
            if request.url.path not in SKIP_PATHS:
                # Use the route TEMPLATE (/orders/{order_id}), not the real path.
                # Real paths contain IDs, which would create millions of metric series.
                route = request.scope.get("route")
                template = getattr(route, "path", "unmatched")
                HTTP_REQUESTS.labels(request.method, template, str(status)).inc()
                HTTP_LATENCY.labels(request.method, template).observe(duration)
                log.info("request", extra={"fields": {
                    "method": request.method,
                    "path": request.url.path,
                    "status": status,
                    "duration_ms": round(duration * 1000, 1),
                }})
            request_id_var.reset(token)