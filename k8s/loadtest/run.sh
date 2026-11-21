#!/usr/bin/env bash
# Usage: k8s/loadtest/run.sh baseline|ramp|spike
set -euo pipefail
PROFILE="${1:-baseline}"
NS=shoplite-perf
DIR="$(cd "$(dirname "$0")" && pwd)"

# Upload the latest script as a ConfigMap
kubectl -n "$NS" create configmap k6-script --from-file=load.js="$DIR/load.js" \
  --dry-run=client -o yaml | kubectl apply -f -

# Jobs can't be edited, so replace it
kubectl -n "$NS" delete job k6 --ignore-not-found
sed "s/__PROFILE__/$PROFILE/" "$DIR/job.yaml" | kubectl -n "$NS" apply -f -

kubectl -n "$NS" wait --for=condition=ready pod -l job-name=k6 --timeout=120s
kubectl -n "$NS" logs -f job/k6