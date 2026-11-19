import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uuid

INVENTORY = "http://localhost:8001"
ORDERS = "http://localhost:8002"


@pytest.fixture(scope="session", autouse=True)
def wait_for_stack():
    """Wait until both services report ready (the stack may still be starting)."""
    deadline = time.time() + 90
    for url in (INVENTORY, ORDERS):
        while True:
            try:
                if httpx.get(f"{url}/readyz", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                pytest.fail(f"{url} never became ready")
            time.sleep(2)


def test_health_endpoints():
    for url in (INVENTORY, ORDERS):
        assert httpx.get(f"{url}/healthz").status_code == 200
        assert httpx.get(f"{url}/readyz").status_code == 200


def test_order_reduces_stock():
    before = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]

    resp = httpx.post(f"{ORDERS}/orders", json={"sku": "BOOK-1", "quantity": 2})
    assert resp.status_code == 201
    order = resp.json()
    assert order["status"] == "CONFIRMED"

    after = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    assert after == before - 2

    fetched = httpx.get(f"{ORDERS}/orders/{order['id']}")
    assert fetched.status_code == 200


def test_out_of_stock_returns_409():
    resp = httpx.post(f"{ORDERS}/orders", json={"sku": "BOOK-1", "quantity": 100000})
    assert resp.status_code == 409


def test_invalid_quantity_rejected():
    resp = httpx.post(f"{ORDERS}/orders", json={"sku": "BOOK-1", "quantity": 0})
    assert resp.status_code == 422


def test_no_oversell_under_concurrency():
    stock = httpx.get(f"{INVENTORY}/stock/MUG-1").json()["quantity"]
    attempts = stock + 20

    def buy(_):
        return httpx.post(f"{ORDERS}/orders",
                          json={"sku": "MUG-1", "quantity": 1}, timeout=10).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(buy, range(attempts)))

    assert codes.count(201) == stock          # exactly the available stock sold
    assert codes.count(409) == 20             # the rest rejected
    assert httpx.get(f"{INVENTORY}/stock/MUG-1").json()["quantity"] == 0

def test_idempotency_key_prevents_double_order():
    key = f"test-{uuid.uuid4()}"
    before = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]

    headers = {"Idempotency-Key": key}
    r1 = httpx.post(f"{ORDERS}/orders", json={"sku": "BOOK-1", "quantity": 1}, headers=headers)
    r2 = httpx.post(f"{ORDERS}/orders", json={"sku": "BOOK-1", "quantity": 1}, headers=headers)

    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]                 # same order returned
    assert r2.headers.get("idempotent-replayed") == "true"
    after = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    assert after == before - 1                                # charged ONCE


def test_reserve_is_idempotent():
    rid = str(uuid.uuid4())
    before = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    for _ in range(3):  # the same reservation, sent three times (like retries)
        r = httpx.post(f"{INVENTORY}/reserve",
                       json={"reservation_id": rid, "sku": "BOOK-1", "quantity": 1})
        assert r.status_code == 200
    after = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    assert after == before - 1


def test_release_returns_stock_once():
    rid = str(uuid.uuid4())
    before = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    httpx.post(f"{INVENTORY}/reserve", json={"reservation_id": rid, "sku": "BOOK-1", "quantity": 2})
    assert httpx.post(f"{INVENTORY}/release", json={"reservation_id": rid}).json()["released"] is True
    assert httpx.post(f"{INVENTORY}/release", json={"reservation_id": rid}).json()["released"] is False
    after = httpx.get(f"{INVENTORY}/stock/BOOK-1").json()["quantity"]
    assert after == before