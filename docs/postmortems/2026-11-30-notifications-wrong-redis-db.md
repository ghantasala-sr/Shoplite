# Postmortem: confirmation emails silently stopped

**Date:** 2026-11-30  **Severity:** SEV-2 (all customers missed confirmations; checkout unaffected)
**Impact:** 15:16 – 15:28 for new orders; affected customers recovered by ~15:36
**Environment:** shoplite-prod (ArgoCD in place)

## Summary
A manual override changed order-service's REDIS_URL from database 0 to database 1 on
the same Redis server. The outbox relay published every event successfully, but to a
database no worker reads. Checkout worked normally; no confirmations were sent.
No alert fired; a customer support ticket reported it.

## Impact
- 3,316 events in the replay window; ~3,150 customers had no confirmation at the time
- Replay recovered all of them; ~164 already-delivered events were skipped by
  idempotency, so no customer received a duplicate
- No failed orders, no data loss

## Detection
- Time to detect: 4 minutes, by a customer (no alert)
- Time to mitigate: 12 minutes; full recovery of affected customers: ~20 minutes
- An earlier signal existed at 15:17: order p95 spike and order rate drop as order-service rolled out

## Timeline
| Time | Event |
|---|---|
| — | Baseline: order rev 13, 4 req/s, 20 ms, 3 pods; inventory rev 17, 8–9 req/s, 8 ms, 3 pods |
| 15:16:01 | Override `REDIS_URL=redis://redis:6379/1` applied; order-service rolled out |
| 15:16 | Notification backlog dropped to a flat 0 |
| 15:16:17 | Last email sent before the incident |
| 15:17 | Order p95 spike; orders by outcome 4.4 → 3.5/s (rollout side effects) |
| 15:20 | Order p95 ~45 ms; support ticket #4821 |
| ~15:22 | Confirmed in Prometheus: orders created 4.2/s, notifications sent 0/s |
| ~15:26 | New order-service pods (6b59c58745); relay logs "outbox published" |
| 15:28 | Mitigated: `kubectl rollout undo deployment/order-service` |
| ~15:30 | Root cause: revision 14 adds REDIS_URL `/1`; revision 15 uses the ConfigMap's `/0` |
| ~15:35 | Replayed the window: `UPDATE outbox SET published_at = NULL` (3,316 rows) |
| ~15:36 | Backlog drained; all affected customers notified |

## Root cause
An env override added outside Git pointed order-service at Redis database 1. Databases
on one Redis server are separate keyspaces, so the relay wrote to a stream no worker reads.
Every component was individually healthy; ArgoCD did not detect the added field.

## Why detection failed
- Alerts covered component health, not the end-to-end outcome (orders → confirmations)
- A backlog of 0 looked healthy; it meant nothing was arriving
- No deploy markers on the dashboard to connect the 15:17 latency change to the rollout

## What went well
- The transactional outbox made full replay possible
- Worker idempotency made a generous replay window safe
- "What changed?" pointed quickly to order-service; rollback restored new orders
- Metrics gave accurate recovery counts (logs did not: 10 lines per pod, deleted pods' logs gone)

## Lessons
1. Component health isn't system health
2. Alert on outcomes, not just components
3. Zero can mean "stopped," not "healthy"
4. A replayable record turns data loss into delay
5. Count with metrics, inspect with logs

## Action items
- [ ] Alert ShopLiteNotificationsNotSent (orders created but nothing sent)
- [ ] Dashboard panel: orders created vs notifications sent
- [ ] Deploy markers on the dashboard (ArgoCD sync annotations)
- [ ] Declare critical connection settings explicitly; restrict manual prod changes
- [ ] Commit the Phase 6 probe tuning (found missing from prod during this investigation)
- [ ] Ship logs to a central store so they survive pod deletion
