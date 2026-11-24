# Postmortem: rogue inventory pod causing slow, retried orders

**Date:** 2026-11-24   **Severity:** SEV-3 (small fraction of orders slow; no failures)
**Duration:** 10:39 – HH:MM   **Environment:** shoplite-prod

## Summary
A manually created pod carrying the label `app=inventory-service` joined the
inventory Service. It delayed every reservation by 2.5 s, longer than order-service's
1 s timeout. Affected calls were retried on healthy pods and succeeded slowly.
No alert fired; the fault was found by investigation.

## Impact
- ~0.2% of orders hit the slow pod during the peak and took 1+ seconds
- No failed orders and no double reservations (idempotent reserve deduplicated late requests)
- p95 latency unchanged (~20 ms), so standard dashboards looked healthy

## Timeline
| Time | Event |
|---|---|
| — | Baseline: inventory 8–9 req/s, 8–10 ms, 3 pods (rev 14); order 4–5 req/s, 20–25 ms, 3 pods (rev 8) |
| 10:39 | Rogue pod `inventory-service-6bf8b6f8b6-q7x2m` created (no owner, only `app` label, ARTIFICIAL_DELAY_MS=2500) |
| 10:39–peak | Fault dormant: existing keep-alive connections pinned to healthy pods |
| ~10:51 | Traffic peak begins (~60 req/s); new connections reach the rogue pod; retries appear |
| 10:53 | NotificationBacklog pending (peak side effect); resolved 10:55 as KEDA scaled workers |
| 10:54 | OutboxBacklog pending (threshold too low for peak traffic) |
| HH:MM | Found 5 inventory pods vs 3–4 expected; one without owner or pod-template-hash |
| HH:MM | Found ARTIFICIAL_DELAY_MS=2500 on that pod |
| HH:MM | Deleted the pod; retries back to 0 |

## Root cause
A pod not managed by any Deployment matched the inventory Service's label selector.
Services route by labels, not by ownership, so it received real traffic.

## Why it was hard to see
- Services balance per connection; long-lived connections stayed on healthy pods until
  the peak forced new ones
- Retries masked the failures; only ~0.2% of requests were affected, invisible to p95
- No alert covers retry rate or per-pod latency
- Peak side effects (backlog alerts) were louder than the actual fault

## What went well
- Idempotent reservations prevented double-reserved stock
- Retries and timeouts kept customers' orders succeeding
- Pod count vs HPA replicas exposed the impostor; labels and owners confirmed it

## Action items
- [ ] Alert on sustained retry / reservation-replay rate
- [ ] Dashboard panel for per-pod p99 latency
- [ ] Alert when pods matching a Service's selector exceed the Deployment's replicas
- [ ] Restrict creating bare pods in prod (RBAC / admission policy)
- [ ] Re-tune ShopLiteOutboxBacklog threshold for peak traffic
- [ ] Consider capping HTTP connection lifetime so new pods get traffic promptly
