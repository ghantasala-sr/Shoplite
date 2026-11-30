# Runbook: something is slightly wrong (partial failure)

**Use when:** retries or replays appear, p99/max rise, or users report occasional
slowness, while error rate and p95 look normal.

1. Confirm it's partial: retries above baseline, errors near 0%
2. Compare pods with baseline and with what controllers want:
   `kubectl -n shoplite-prod get pods`, `get hpa`, `get deployment`
3. Check ownership: `kubectl -n shoplite-prod get pods -l app=<svc> --show-labels`
   (Deployment pods have pod-template-hash; names can be faked, labels and owners can't)
4. Which pods does the Service route to? `kubectl -n shoplite-prod get endpoints <svc>`
5. Compare the odd pod's env with a normal pod
6. Mitigate: delete an unmanaged pod (nothing recreates it), or a single bad Deployment pod
7. Verify: endpoints match replicas; retries back to baseline
8. Remember: p95 hides anything under 5% of requests; ArgoCD doesn't show unmanaged
   pods unless orphaned warnings are on
