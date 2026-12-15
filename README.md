# ShopLite

![CI](https://github.com/ghantasala-sr/Shoplite/actions/workflows/ci.yml/badge.svg)

A small four-service order platform, built to learn what **operating software in
production** involves: deploying it safely, observing it, load testing it until it
breaks, surviving failures, and debugging incidents without knowing the cause in advance.

It runs on a local Kubernetes cluster (kind) and on **AWS** (EKS, RDS, an Application
Load Balancer). The application is deliberately simple; the operational practices
around it are the point.

**Highlights**
- Load tested to the breaking point, then autoscaled: capacity ~400 → ~650 req/s, failures 9% → under 1%
- Three blind incident drills with blameless postmortems, including a silent failure where replaying a
  transactional outbox recovered ~3,150 missed notifications with zero duplicates
- Migrated the event backbone from Redis Streams to Kafka live; 65 events stranded during the rollout
  were identified exactly and replayed from the outbox
- Deployed to AWS across two availability zones (EKS, RDS Postgres, public ALB), then killed a node
  and rebooted the database to see what a multi-AZ cluster does and doesn't protect
- GitOps with ArgoCD, deploys by pull request, credentials as Sealed Secrets, SLO-based alerting

## Architecture

```mermaid
flowchart LR
    C[Customers] --> O[order-service<br/>FastAPI · HPA]
    O -->|reserve: retries + circuit breaker| I[inventory-service<br/>FastAPI · HPA]
    I --> IDB[(inventory DB<br/>Postgres)]
    O --> ODB[(orders DB<br/>orders + outbox)]
    ODB -->|outbox relay, keyed by order_id| K[(Kafka topic orders-prod<br/>6 partitions · 7-day retention)]
    K -->|group notifications-prod| W[notification-worker<br/>KEDA on consumer lag]
    K -->|group analytics-prod| AN[analytics-worker]
    W --> R[(Redis<br/>idempotency keys)]
```

```mermaid
flowchart LR
    G[GitHub Actions<br/>lint · test · multi-arch build] --> GH[GHCR<br/>images tagged by SHA]
    GH --> KO[Kustomize overlays<br/>staging · prod · perf · aws]
    KO -->|ArgoCD syncs from Git| CL[kind or EKS]
    CL --> P[Prometheus] --> GR[Grafana dashboards]
    P --> A[SLO alert rules]
```

## What's in it

| Area | Practices |
|---|---|
| Services | FastAPI, Postgres per service, Alembic migrations |
| Events | Kafka (Strimzi, KRaft) with per-environment topics, keyed partitioning, independent consumer groups, at-least-once delivery with idempotent consumers |
| Resilience | Transactional outbox, idempotent reservations, retries with jitter, circuit breaker, idempotency keys, compensation |
| Delivery | CI (lint, smoke tests, multi-arch images), Kustomize overlays, GitOps with ArgoCD, promotion by pull request |
| Kubernetes | Rolling updates with readiness gates, preStop hooks, StatefulSets, HPA on CPU, KEDA on Kafka consumer lag |
| Cloud (AWS) | VPC with public and private subnets, EKS node group across 2 AZs, RDS Postgres, ALB via the AWS Load Balancer Controller, gp3 storage via the EBS CSI driver, IRSA for pod permissions |
| Observability | Structured JSON logs with request IDs, Prometheus metrics, Kafka lag via kafka-exporter, Grafana dashboards as code, SLO-based and end-to-end alerts |
| Security | Credentials as Sealed Secrets (sealed per cluster), private subnets, a database reachable only from cluster nodes, TLS to RDS |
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

## Running on AWS

The same app, deployed by ArgoCD from a dedicated `aws` overlay. Built first by hand in
the console to learn each piece; Terraform is next.

```mermaid
flowchart LR
    U[Customers] -->|HTTP| ALB[ALB<br/>public subnets]
    subgraph VPC[VPC · us-east-2 · 2 AZs]
      ALB -->|pod IPs| EKS[EKS node group<br/>2 nodes, 2a + 2b<br/>services · Kafka · Redis · ArgoCD]
      EKS -->|5432, TLS| RDS[(RDS Postgres 18<br/>private subnets)]
      EKS -->|outbound only| NAT[NAT gateway]
    end
    NAT --> GH[GHCR · GitHub]
```

| Piece | On kind | On AWS |
|---|---|---|
| Databases | Postgres StatefulSets | **RDS** (one instance, `inventory` and `orders` databases); the overlay deletes the in-cluster Postgres |
| Public access | port-forward | **ALB**, routing `/orders` and `/stock` straight to pod IPs |
| Storage | local path | **gp3 EBS** disks, created in the pod's zone (`WaitForFirstConsumer`) |
| Secrets | sealed for kind | **re-sealed for EKS** (a sealed secret only decrypts on its own cluster) |
| Pod AWS permissions | none needed | **IRSA**: an IAM role trusted only by one service account |
| Replicas | HPA 3–8 | HPA 2–4, sized for two small nodes |

**Experiments on real infrastructure**

| Experiment | What it showed |
|---|---|
| Terminated the node running Kafka | Stateless pods rescheduled onto the other zone; Kafka and Redis waited for a node in **their disk's zone**, because EBS volumes are zonal. Pods on an unreachable node are only evicted after ~5 minutes. Grafana went dark too, because monitoring ran on the failed node |
| Rebooted RDS (Single-AZ) | A single database is a single point of failure; Multi-AZ adds a synchronous standby with DNS failover |

The production answers: Kafka with 3 brokers in 3 zones (replication factor 3, `acks=all`,
`min.insync.replicas=2`) or MSK; RDS Multi-AZ; monitoring replicated or outside the cluster.

## Why these patterns matter for data systems

The same problems show up in data pipelines: the transactional outbox is commonly paired with
change-data-capture (for example, Debezium streaming the outbox table to Kafka), idempotent
consumers make at-least-once delivery safe, consumer lag is the key health signal for streaming
jobs, and replaying a durable log is how pipelines recover from bad deploys and backfill.

## Migrating to Kafka

The event backbone moved from Redis Streams to Kafka without downtime:

- Staging switched first; prod kept images that ignore the new setting until promoted by PR
- Kafka retention made the order safe in one direction: events published before consumers
  switched simply waited in the topic
- During the prod rollout, old and new pods ran side by side and **65 events** landed in the
  old Redis stream. They were identified exactly (everything after the consumer group's
  last-delivered ID), and only those outbox rows were replayed into Kafka
- The cleaner design is a dual-read period: consumers read both backbones until the old one drains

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

Docker Compose runs the services with Redis Streams as the event backend (the code supports
both); Kubernetes runs them on Kafka. Passwords in `docker-compose.yml` are for local
development only.

## Kubernetes setup (summary)

**Local (kind)**
1. `kind create cluster --name shoplite`
2. Install kube-prometheus-stack, metrics-server, KEDA, Sealed Secrets, Strimzi and ArgoCD
3. Seal database credentials per namespace with `kubeseal`
4. `kubectl apply -f k8s/argocd/` and let ArgoCD sync Kafka, staging, prod and monitoring
5. Deploy by pull request: `scripts/promote.sh <staging|prod> <sha>`

**AWS (EKS)**
1. VPC (2 AZs, public and private subnets tagged for load balancers, one NAT gateway), EKS cluster with the EBS CSI driver, a node group, and a default `gp3` StorageClass
2. RDS Postgres in the private subnets, with a security group allowing only the cluster's security group on 5432; create the `app` user and both databases
3. Install the same platform tools plus the AWS Load Balancer Controller (IRSA)
4. Seal the RDS connection strings (`sslmode=require`) with the EKS controller into `k8s/overlays/aws/`
5. Apply `k8s/argocd/shoplite-kafka.yaml`, `k8s/argocd/shoplite-monitoring.yaml` and `k8s/argocd-eks/shoplite-aws.yaml`
6. Tear down when done: Ingress (ALB), node group, cluster, RDS, NAT gateway and its Elastic IP, VPC, leftover EBS volumes

## Repo layout

```
inventory-service/  order-service/  notification-worker/  analytics-worker/   # services
k8s/base/           k8s/overlays/{staging,prod,perf,aws}/                     # Kustomize
k8s/kafka/          k8s/monitoring/  k8s/argocd/  k8s/argocd-eks/             # Kafka, observability, GitOps
k8s/loadtest/                                                                 # k6
docs/postmortems/   docs/runbooks/                                            # operations
scripts/promote.sh                                                            # promotion by PR
```

## Known gaps

- Single Kafka broker with one copy of each event, on a zonal disk; a zone failure stalls the event backbone (3 brokers or MSK would fix it)
- On AWS: one NAT gateway (a single zone for outbound traffic), Single-AZ RDS, and monitoring that runs on the nodes it watches
- RDS connections use `sslmode=require` (encrypted, not certificate-verified); `verify-full` with the RDS CA bundle is next
- Local Postgres runs in containers while AWS runs RDS Postgres 18, so the two environments differ by major version
- The AWS environment is built by hand in the console; Terraform is the next step
- Malformed events are logged and skipped; a dead-letter topic would keep them for inspection and replay
- The analytics counters aren't idempotent, so a replay recounts history; backfills should recompute from scratch
- GitOps doesn't catch fields or resources added outside Git; RBAC and admission policies are next
- Platform tools (Prometheus, KEDA, Sealed Secrets, Strimzi, ArgoCD, the Load Balancer Controller) are installed by hand, not yet managed by ArgoCD
- The perf overlay inherits prod's SealedSecret (locked to the prod namespace) and an outdated KEDA patch
- Database credentials in early commits were plaintext (local cluster only); rotation is planned
- Changes to `k8s/base` reach every environment at once; CI doesn't yet validate rendered Kubernetes config
