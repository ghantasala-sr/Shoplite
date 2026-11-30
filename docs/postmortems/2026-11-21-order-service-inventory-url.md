# Postmortem: order-service unable to reach inventory-service

**Date:** 2026-11-21  **Severity:** SEV-2 (all orders failing; browsing unaffected)
**Impact:** 12:14 – ~12:41 (~27 minutes)  **Environment:** shoplite-prod

## Summary
A manual configuration change pointed order-service at the wrong port for
inventory-service (8080 instead of 8000). Every order failed until the override was
removed. Inventory itself was healthy throughout.

## Impact
- Order error rate 100% for ~27 minutes
- Order p95 rose from 20–25 ms to 1.5–2.5 s
- Inventory traffic fell from 8 to 2 req/s (reserve calls stopped arriving)
- Stock views unaffected; no data loss; no partially created orders

## Detection
- Time to detect: ~0 minutes (alert fired the minute the change rolled out)
- Time to mitigate: ~26 minutes

## Timeline
| Time | Event |
|---|---|
| — | Baseline: inventory 8 req/s at 5 ms, order 4 req/s at 20–25 ms, 3 pods each |
| 12:14 | New order-service revision with `INVENTORY_URL=http://inventory-service:8080` |
| 12:14 | ShopLiteHighErrorRate firing |
| 12:15 | ShopLiteHighLatency firing (order p95 1.5–2.5 s) |
| 12:16 | Impact assessed: errors 100%, inventory 8 → 2 req/s, order 4 → 2 req/s |
| 12:26 | ShopLiteCircuitOpen firing |
| ~12:30 | Noticed order-service pods created at 12:14; suspected HPA (ruled out) |
| 12:35 | Ran `kubectl apply -k k8s/overlays/prod`: no effect |
| 12:37 | Found the INVENTORY_URL override; ConfigMap has `:8000` |
| 12:40 | Removed override: `kubectl set env deployment/order-service INVENTORY_URL-` |
| ~12:41 | Error rate back to 0% |

## Root cause
An env override added with `kubectl set env`, outside Git, replaced the ConfigMap's
INVENTORY_URL. Container `env` entries take priority over `envFrom`. Calls to port 8080
on the inventory Service timed out, so orders failed slowly and the breaker opened.

## Why it took 26 minutes
- Mitigation waited for diagnosis; a rollback at 12:14–12:18 would have limited impact to ~4 min
- HPA metric warnings from new pods were a red herring
- `kubectl apply` reported success but doesn't remove fields it never applied
- Logs showed `circuit_open`, a consequence; the first failures were further back

## What went well
- Alerts fired within a minute; a baseline made impact easy to quantify
- Structured logs with request IDs; the breaker protected inventory

## Lessons
1. When a change lines up with the start of errors, roll back first
2. `circuit_open` is a symptom; find the first failures
3. `kubectl apply` and `kubectl diff` don't see fields added outside Git
4. A drop in a downstream service's traffic means callers stopped reaching it

## Action items
- [x] GitOps with ArgoCD (Phase 8); note it also misses added fields
- [ ] Restrict direct kubectl changes in prod (RBAC, admission policies)
- [ ] Declare critical settings explicitly so changes become visible drift
- [ ] Deploy markers on the dashboard
