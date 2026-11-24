# Runbook: "Something is slightly wrong" (partial failure)

Use when: retries or replays appear, p99/max latency rise, or users report
occasional slowness, but error rate and p95 look normal.

1. **Confirm it's partial:** Retries and replays panel above baseline? Errors near 0%?
2. **Compare pods with baseline and with what controllers want:**
   kubectl -n shoplite-prod get pods
   kubectl -n shoplite-prod get hpa
   kubectl -n shoplite-prod get deployment
3. **Check who owns each pod of the affected service:**
   kubectl -n shoplite-prod get pods -l app=<svc> --show-labels
   (every Deployment pod has pod-template-hash; one without it isn't from the Deployment)
4. **Check which pods the Service routes to:**
   kubectl -n shoplite-prod get endpoints <svc>
5. **Compare the odd pod's env with a normal pod:**
   kubectl -n shoplite-prod get pod <pod> -o jsonpath='{.spec.containers[0].env}'
6. **Mitigate:** delete an unmanaged pod (nothing recreates it), or delete a single bad
   Deployment pod (it's replaced with a fresh one)
7. **Verify:** endpoints match replicas; retries back to baseline
8. **Remember:** p95 hides problems under 5% of requests. Look at retries, p99, max, and per-pod data.
