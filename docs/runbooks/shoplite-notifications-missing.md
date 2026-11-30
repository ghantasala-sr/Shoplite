# Runbook: customers not receiving confirmations

**Use when:** ShopLiteNotificationsNotSent fires, or customers report missing emails.

1. Confirm in Prometheus (Graph view):
   - `sum(rate(orders_total{namespace="shoplite-prod",result="created"}[1m]))`
   - `sum(rate(notifications_total{namespace="shoplite-prod",result="sent"}[1m]))`
2. Backlog 0: healthy or nothing arriving? Flat 0 with orders flowing and no emails = nothing arriving
3. Outbox panel: growing → relay can't publish (Redis unreachable); flat → publishing somewhere the workers don't read
4. What changed? ArgoCD history, rollout history and pod hashes for order-service and the worker.
   If a change lines up, roll back first
5. Compare REDIS_URL (host, port, database number) on order-service and the worker:
   `kubectl -n shoplite-prod get deployment order-service notification-worker -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.template.spec.containers[0].env}{"\n"}{end}'`
6. Recover affected customers by replaying the window from the outbox:
   `UPDATE outbox SET published_at = NULL WHERE created_at >= '<start>' AND created_at < '<end>';`
   Worker idempotency skips anything already delivered
7. Verify with metrics, not logs: `increase(notifications_total{result="sent"}[30m])` and `{result="duplicate_skipped"}`
8. Clean up data written to the wrong place
