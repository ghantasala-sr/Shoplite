# Postmortem: rogue inventory pod causing slow, retried orders

**Date:** 2026-11-24  **Severity:** SEV-3 (small fraction of orders slow; no failures)
**Impact:** 10:39 – HH:MM (fill in)  **Environment:** shoplite-prod

## Summary
A manually created pod with the label `app=inventory-service` joined the inventory
Service and delayed every reservation by 2.5 s, past order-service's 1 s timeout.
Affected calls were retried on healthy pods and succeeded slowly. No alert fired.

## Impact
- ~0.2% of orders slow (1+ s) during the traffic peak
- No failed orders; no double reservations (idempotent reserve deduplicated late requests)
- p95 unchanged (~20 ms), so dashboards looked healthy

## Timeline
| Time | Event |
|---|---|
| — | Baseline: inventory 8–9 req/s, 8–10 ms, 3 pods (rev 14); order 4–5 req/s, 20–25 ms, 3 pods (rev 8) |
| 10:39 | Rogue pod `inventory-service-6bf8b6f8b6-q7x2m` created: no owner, only `app` label, ARTIFICIAL_DELAY_MS=2500 |
| 10:39–peak | Dormant: existing keep-alive connections pinned to healthy pods |
| ~10:51 | Traffic peak (~60 req/s); new connections reach the rogue pod; retries appear (~0.125/s) |
| 10:53 | NotificationBacklog pending (peak side effect); resolved 10:55 as KEDA scaled workers |
| 10:54 | OutboxBacklog pending (threshold too low for peak traffic) |
| HH:MM | Found 5 inventory pods vs 3–4 expected; one without owner or pod-template-hash |
| HH:MM | Found ARTIFICIAL_DELAY_MS=2500 on it; deleted the pod; retries back to 0 |

## Root cause
A pod not managed by any Deployment matched the inventory Service's selector.
Services route by labels, not ownership.

## Why it was hard to see
- Services balance per connection; long-lived connections stayed on healthy pods until the peak
- Retries masked failures; ~0.2% of requests is invisible to p95
- No alert on retry rate or per-pod latency; peak side effects were louder than the fault

## What went well
- Idempotency prevented double-reserved stock; retries kept orders succeeding
- Pod count vs HPA replicas exposed the impostor; labels and owners confirmed it

## Action items
- [ ] Alert on sustained retry / replay rate
- [ ] Per-pod p99 latency panel
- [ ] Alert when pods matching a Service exceed the Deployment's replicas
- [ ] Restrict bare pods in prod (RBAC / admission policy); ArgoCD orphaned warnings enabled
- [ ] Re-tune ShopLiteOutboxBacklog for peak traffic
- [ ] Cap HTTP connection lifetime so new pods get traffic promptly
