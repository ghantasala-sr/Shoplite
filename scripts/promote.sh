#!/usr/bin/env bash
# Usage: scripts/promote.sh <staging|prod> <full-git-sha>
set -euo pipefail
ENV="$1"; SHA="$2"; SHORT="${SHA:0:7}"
FILE="k8s/overlays/$ENV/kustomization.yaml"

# Refuse to deploy an image that doesn't exist (or lacks arm64)
for s in inventory-service order-service notification-worker analytics-worker; do
  docker manifest inspect "ghcr.io/ghantasala-sr/shoplite-$s:$SHA" | grep -q arm64 \
    || { echo "Image for $s at $SHORT missing or not arm64"; exit 1; }
done

git checkout main && git pull
git checkout -b "deploy-$ENV-$SHORT"
sed -i '' -E "s/newTag: .*/newTag: $SHA/" "$FILE"
git commit -am "Deploy $SHORT to $ENV"
git push -u origin HEAD
echo "Open a pull request for deploy-$ENV-$SHORT and merge it to deploy."