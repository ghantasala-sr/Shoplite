# ShopLite

![CI](https://github.com/ghantasala-sr/Shoplite/actions/workflows/ci.yml/badge.svg)

A small three-service order platform, built to learn what **operating software in
production** involves: deploying it safely, observing it, load testing it until it
breaks, surviving failures, and debugging incidents without knowing the cause in advance.

Everything runs on a local Kubernetes cluster (kind). The application is deliberately
simple; the operational practices around it are the point.



**Highlights**
- Load tested to the breaking point, then autoscaled: capacity ~400 → ~650 req/s, failures 9% → under 1%
- Three blind incident drills with blameless postmortems, including a silent failure where replaying a
  transactional outbox recovered ~3,150 missed notifications with zero duplicates
- GitOps with ArgoCD, deploys by pull request, credentials as Sealed Secrets, SLO-based alerting

## Architecture

```mermaid
flowchart LR
    C[Customers] --> O[order-service<br/>FastAPI · HPA 3–8]
    O -->|reserve: retries + circuit breaker| I[inventory-service<br/>FastAPI · HPA 3–8]
    I --> IDB[(inventory-db<br/>Postgres)]
    O --> ODB[(order-db<br/>orders + outbox)]
    ODB -->|outbox relay| R[(Redis Stream<br/>AOF)]
    R --> W[notification-worker<br/>KEDA on backlog]
```

```mermaid
flowchart LR
    G[GitHub Actions<br/>lint · test · multi-arch build] --> GH[GHCR<br/>images tagged by SHA]
    GH --> K[Kustomize overlays<br/>staging · prod · perf]
    K -->|ArgoCD syncs from Git| CL[kind cluster]
    CL --> P[Prometheus] --> GR[Grafana dashboards]
    P --> A[SLO alert rules]
```

## What's in it

| Area | Practices |
|---|---|
| Services | FastAPI, Postgres per service, Redis Streams, Alembic migrations |
| Resilience | Transactional outbox, idempotent reservations, retries with jitter, circuit breaker, idempotency keys, compensation |
| Delivery | CI (lint, smoke tests, multi-arch images), Kustomize overlays, GitOps with ArgoCD, promotion by pull request |
| Kubernetes | Rolling updates with readiness gates, preStop hooks, StatefulSets, HPA on CPU, KEDA on queue lag |
| Observability | Structured JSON logs with request IDs, Prometheus metrics, Grafana dashboards as code, SLO-based and end-to-end alerts |
| Security | Database credentials stored as Sealed Secrets (encrypted for the cluster) |
| Operations | k6 load tests, blind incident drills, blameless postmortems, runbooks |

## Results

Load tests ran on a perf environment (a copy of prod) on a laptop, so absolute numbers
reflect the hardware; the method is what transfers.

| Test | Result |
|---|---|
| Stress, 1 pod per service | Knee at ~400 req/s. The bottleneck was inventory-service, which receives traffic from users *and* from order-service |
| Stress, autoscaling to 4 pods | Knee moved to ~600–650 req/s; failures fell from 9% to under 1%; worst-case latency from 31.7 s to 4.7 s |
| 600/s spike, pre-scaled vs autoscaled | Pre-scaling cut p95 by 62% but not failures: it fixes reaction time, not capacity |

## Incidents

Three blind drills, each with a postmortem and runbook in [`docs/`](docs/README.md):

| Incident | Shape | Key lesson |
|---|---|---|
| [Wrong inventory port](docs/postmortems/2026-11-21-order-service-inventory-url.md) | Loud: 100% of orders failing for ~27 min | Roll back the change that lines up with the errors first; `kubectl apply` doesn't remove manual overrides |
| [Rogue inventory pod](docs/postmortems/2026-11-24-rogue-inventory-pod.md) | Partial: ~0.2% of orders slow | Services route by labels; partial failures hide below p95 |
| [Emails silently stopped](docs/postmortems/2026-11-30-notifications-wrong-redis-db.md) | Silent: every component healthy, reported by a customer | Alert on end-to-end outcomes; replaying the outbox recovered ~3,150 notifications with zero duplicates |

## GitOps findings

Experiments run with ArgoCD (self-heal and prune enabled):

| Change | Result |
|---|---|
| Deleted a Service, edited a declared ConfigMap value | Reverted automatically within seconds |
| Bad config merged through Git | Deployed faithfully; found in seconds from sync history; fixed by `git revert` (12 min of impact) |
| Env field added by hand, rogue pod created by hand | Not detected: GitOps compares what Git declares, not what's added outside it |
| Resource removed from Git | Pruned from every environment |

## Run it locally

```bash
docker compose up --build -d
pip install -r requirements-dev.txt
pytest -v
```

Passwords in `docker-compose.yml` are for local development only.

## Kubernetes setup (summary)

1. `kind create cluster --name shoplite`
2. Install kube-prometheus-stack, metrics-server, KEDA, Sealed Secrets and ArgoCD
3. Seal database credentials per namespace with `kubeseal` (see `k8s/overlays/*/db-credentials.sealed.yaml`)
4. `kubectl apply -f k8s/argocd/` and let ArgoCD sync staging, prod and monitoring from Git
5. Deploy by pull request: `scripts/promote.sh <staging|prod> <sha>`

## Repo layout

```
inventory-service/  order-service/  notification-worker/   # services
k8s/base/           k8s/overlays/{staging,prod,perf}/      # Kustomize
k8s/monitoring/     k8s/argocd/     k8s/loadtest/          # observability, GitOps, k6
docs/postmortems/   docs/runbooks/                         # operations
scripts/promote.sh                                         # promotion by PR
```

## Why these patterns matter for data systems

The same problems show up in data pipelines: the transactional outbox is commonly paired with
change-data-capture (for example, Debezium streaming the outbox table to Kafka), idempotent
consumers make at-least-once delivery safe, consumer lag is the key health signal for streaming
jobs, and replaying a durable log is how pipelines recover from bad deploys. Next, the event
backbone moves from Redis Streams to Kafka.

## Known gaps

- Single-node cluster: no cluster autoscaler or node-failure testing yet
- GitOps doesn't catch fields or resources added outside Git; RBAC and admission policies are next
- Platform tools (Prometheus, KEDA, Sealed Secrets, ArgoCD) are installed by hand, not yet managed by ArgoCD
- The perf overlay inherits prod's SealedSecret, which is locked to the prod namespace; recreating perf needs its own
- Database credentials in early commits were plaintext (local cluster only); rotation is planned
- Changes to `k8s/base` reach every environment at once; CI doesn't yet validate rendered Kubernetes config
