# Runbook: ShopLiteHighErrorRate

**Meaning:** more than 5% of a service's requests return 5xx.
**Goal:** stop user impact first, root cause second.

## 1. Assess impact (1–2 min)
Grafana, ShopLite dashboard, `shoplite-prod`:
- Error rate: which service, how high?
- Orders by outcome: which failure reason?
- Requests per second: did a downstream service's traffic drop?
- p95 latency: failing fast or slow?

## 2. What changed? (1–2 min)
- ArgoCD: shoplite-prod → History and Rollback (changes through Git)
- `kubectl -n shoplite-prod rollout history deployment/<service>` and pod hashes (any change)
- `kubectl -n shoplite-prod get events --sort-by=.lastTimestamp | tail -20`

## 3. If a change lines up with the errors: roll back now
- Through Git: revert the PR (safe, audited, slower)
- Emergency: ArgoCD History and Rollback (seconds; disables auto-sync until Git is fixed)
- Not from Git: `kubectl -n shoplite-prod rollout undo deployment/<service>`

## 4. Locate
- First failures, ignoring the breaker:
  `kubectl -n shoplite-prod logs -l app=<service> --prefix --tail=500 | grep -iE "warn|error" | grep -v circuit_open`
- Dependency healthy and receiving traffic? `kubectl -n shoplite-prod get endpoints <dependency>`
- Drift outside Git: compare the container's actual env with Git
  `kubectl -n shoplite-prod get deployment <service> -o jsonpath='{.spec.template.spec.containers[0].env}'`
  Note: `kubectl diff -k` and ArgoCD do NOT show fields added outside Git.

## 5. Mitigation options
| Situation | Action |
|---|---|
| Bad revision | Roll back (step 3) |
| Env override outside Git | `kubectl set env deployment/<service> NAME-` |
| Dependency down | Restore it; the breaker keeps callers failing fast |
| One bad pod | `kubectl delete pod <pod>` |

## 6. Verify and follow up
- Error rate 0%, alerts resolved, breaker closed
- Make Git and the cluster match; write a blameless postmortem
