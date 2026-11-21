# Postmortem: order-service unable to reach inventory-service

**Date:** 2026-11-21
**Duration of impact:** 12:14 – ~12:41 (~27 minutes)
**Severity:** SEV-2 (all orders failing; browsing unaffected)
**Environment:** shoplite-prod

## Summary

A manual configuration change pointed order-service at the wrong port for
inventory-service (8080 instead of 8000). Every order failed until the override
was removed. Inventory itself was healthy throughout.

## Impact

- Order error rate: 100% for ~27 minutes
- Order p95 latency rose from 20–25 ms to 1.5–2.5 s
- Inventory traffic fell from 8 to 2 req/s (reserve calls stopped arriving)
- Order traffic fell from 4 to 2 req/s
- Stock views were unaffected
- No data loss and no partially created orders

## Detection

| Metric | Value |
|---|---|
| Time to detect | ~0 minutes (alert fired the same minute the change rolled out) |
| Time to mitigate | ~26 minutes |

## Timeline

| Time | Event |
|---|---|
| — | Baseline: inventory 8 req/s at 5 ms, order 4 req/s at 20–25 ms, 3 pods each |
| 12:14 | New order-service revision rolled out with an `INVENTORY_URL` override (`:8080`) |
| 12:14 | `ShopLiteHighErrorRate` firing |
| 12:15 | `ShopLiteHighLatency` pending, then firing (order p95 1.5–2.5 s) |
| 12:16 | Impact assessed: error rate 100%, inventory 8 → 2 req/s, order 4 → 2 req/s |
| 12:26 | `ShopLiteCircuitOpen` firing |
| ~12:30 | Noticed order-service pods created at 12:14; suspected HPA (ruled out: scaling cannot cause 5xx) |
| 12:35 | Ran `kubectl apply -k k8s/overlays/prod`: no effect |
| 12:37 | Found `INVENTORY_URL=http://inventory-service:8080` override; ConfigMap has `:8000` |
| 12:40 | Removed override: `kubectl set env deployment/order-service INVENTORY_URL-` |
| ~12:41 | Error rate back to 0%, alerts resolving |

## Root cause

An environment variable override was added to order-service with `kubectl set env`,
outside Git. It replaced the correct `INVENTORY_URL` from the ConfigMap, because
container `env` entries take priority over `envFrom`. Calls to port 8080 on the
inventory Service went unanswered and timed out (1 s per attempt, 3 attempts plus
backoff), so every order failed slowly, and the circuit breaker eventually opened.

## Why it took 26 minutes

- **Mitigation waited for diagnosis.** New pods appeared at 12:14, the same minute
  as the first alert. A rollback then would have limited impact to ~4 minutes.
- **Red herring.** HPA "unable to get metrics" events from the new pods drew attention.
- **A "restore from Git" that didn't restore.** `kubectl apply -k` reported success,
  but `apply` only manages fields defined in Git, so the manual override survived.
- **The breaker hid the first error.** Logs showed `circuit_open`, a consequence;
  the original failures (timeouts) were further back in the logs.

## What went well

- Alerts fired within a minute of the change
- A baseline was recorded before the incident, making impact easy to quantify
- Request IDs and structured logs made failures searchable
- The circuit breaker stopped order-service from hammering inventory

## Lessons

1. When a change lines up with the start of errors, roll back first, investigate after.
2. `circuit_open` is a symptom; look for the first failures before the breaker tripped.
3. `kubectl apply` does not remove changes made outside Git.
4. A drop in a downstream service's traffic means callers stopped reaching it.

## Action items

- [ ] Detect drift between Git and the cluster automatically (ArgoCD, Phase 8)
- [ ] Restrict direct `kubectl` changes in prod; all changes go through Git
- [ ] Runbook for `ShopLiteHighErrorRate` that starts with recent changes and rollback
- [ ] Show Deployment changes as annotations on the Grafana dashboard
