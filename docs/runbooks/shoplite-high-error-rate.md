# Runbook: ShopLiteHighErrorRate

**Alert meaning:** more than 5% of a service's requests are returning 5xx.
**Goal:** stop the user impact first, find the root cause second.

## 1. Acknowledge and assess impact (1–2 minutes)

- Note the time the alert fired.
- Grafana, ShopLite dashboard, environment `shoplite-prod`:
  - Error rate: which service, how high?
  - Orders by outcome: which failure reason?
  - Requests per second: did any service's traffic drop? (callers may have stopped reaching it)
  - p95 latency: failing fast or failing slow?

## 2. What changed? (1–2 minutes)

```bash
kubectl -n shoplite-prod get pods
kubectl -n shoplite-prod rollout history deployment/order-service
kubectl -n shoplite-prod rollout history deployment/inventory-service
kubectl -n shoplite-prod get events --sort-by=.lastTimestamp | tail -20
```

Look for new pod hashes, young pod ages, or a new revision close to when errors began.

## 3. If something changed shortly before the errors: roll back now

```bash
kubectl -n shoplite-prod rollout undo deployment/<service>
kubectl -n shoplite-prod rollout status deployment/<service>
```

Don't wait to understand the change. Investigate after users recover.

## 4. If nothing changed, or the rollback didn't help: locate

First failures, ignoring the breaker's follow-on errors:

```bash
kubectl -n shoplite-prod logs -l app=order-service --prefix --tail=500 \
  | grep -iE "warn|error" | grep -v circuit_open | head -10
```

Is the dependency healthy, and is it receiving traffic?

```bash
kubectl -n shoplite-prod get pods -l app=inventory-service
kubectl -n shoplite-prod logs -l app=inventory-service --prefix --since=5m | head
kubectl -n shoplite-prod get endpoints inventory-service
```

Check for config drift (changes made outside Git):

```bash
kubectl -n shoplite-prod get deployment order-service \
  -o jsonpath='{.spec.template.spec.containers[0].env}'; echo
kubectl diff -k k8s/overlays/prod
```

In Git, the container `env` list only contains `DATABASE_URL`. Anything else is an override.

## 5. Mitigation options

| Situation | Action |
|---|---|
| Recent bad revision | `kubectl rollout undo deployment/<service>` |
| Env override added outside Git | `kubectl set env deployment/<service> NAME-` |
| Dependency down | Restore the dependency; the breaker keeps order-service failing fast meanwhile |
| One bad pod | `kubectl delete pod <pod>` |

Note: `kubectl apply -k` does **not** remove changes made with `kubectl set ...`.

## 6. Verify recovery

- Error rate back to 0%
- Orders by outcome back to `created`
- `ShopLiteHighErrorRate` and `ShopLiteCircuitOpen` resolved
  (the breaker closes after its next successful trial call, within ~10 seconds)

## 7. Afterwards

- Make Git and the cluster match again (`kubectl diff -k k8s/overlays/prod` shows nothing)
- Write a blameless postmortem in `docs/postmortems/`
- Update this runbook with anything that would have saved time
