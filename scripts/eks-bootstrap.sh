#!/usr/bin/env bash
# Installs ShopLite's platform tools on the Terraform-built EKS cluster.
# Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."

TF=infra/terraform
REGION=$(terraform -chdir=$TF output -raw region)
CLUSTER=$(terraform -chdir=$TF output -raw cluster_name)
VPC_ID=$(terraform -chdir=$TF output -raw vpc_id)
ALB_ROLE=$(terraform -chdir=$TF output -raw alb_controller_role_arn)

aws eks update-kubeconfig --region "$REGION" --name "$CLUSTER" --alias eks-shoplite >/dev/null
kubectl config use-context eks-shoplite

echo "== 1/7 gp3 default StorageClass (before anything requests a disk)"
kubectl apply -f - <<'EOF'
apiVersion: storage.k8s.io/v1
kind: StorageClass
metadata:
  name: gp3
  annotations:
    storageclass.kubernetes.io/is-default-class: "true"
provisioner: ebs.csi.aws.com
volumeBindingMode: WaitForFirstConsumer
allowVolumeExpansion: true
reclaimPolicy: Delete
parameters:
  type: gp3
  encrypted: "true"
EOF
kubectl annotate storageclass gp2 storageclass.kubernetes.io/is-default-class=false --overwrite >/dev/null 2>&1 || true

echo "== Helm repos"
helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/ >/dev/null 2>&1 || true
helm repo add kedacore https://kedacore.github.io/charts >/dev/null 2>&1 || true
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo add eks https://aws.github.io/eks-charts >/dev/null 2>&1 || true
helm repo add argo https://argoproj.github.io/argo-helm >/dev/null 2>&1 || true
helm repo update >/dev/null

echo "== 2/7 Sealed Secrets"
kubectl apply -f https://github.com/bitnami/sealed-secrets/releases/download/v0.40.0/controller.yaml

echo "== 3/7 metrics-server and KEDA"
helm upgrade --install metrics-server metrics-server/metrics-server -n kube-system --wait
helm upgrade --install keda kedacore/keda -n keda --create-namespace --wait

echo "== 4/7 kube-prometheus-stack"
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace -f k8s/monitoring/values.yaml \
  --set kubeControllerManager.enabled=false \
  --set kubeScheduler.enabled=false \
  --set kubeEtcd.enabled=false \
  --wait --timeout 10m

echo "== 5/7 Strimzi operator"
kubectl create namespace kafka --dry-run=client -o yaml | kubectl apply -f -
# server-side apply: Strimzi's CRDs are too large for a client-side apply
kubectl apply --server-side -n kafka -f 'https://strimzi.io/install/latest?namespace=kafka'
kubectl -n kafka rollout status deployment/strimzi-cluster-operator --timeout=5m

echo "== 6/7 AWS Load Balancer Controller (IRSA role from Terraform)"
helm upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller -n kube-system \
  --set clusterName="$CLUSTER" \
  --set region="$REGION" \
  --set vpcId="$VPC_ID" \
  --set serviceAccount.create=true \
  --set serviceAccount.name=aws-load-balancer-controller \
  --set serviceAccount.annotations."eks\.amazonaws\.com/role-arn"="$ALB_ROLE" \
  --wait

echo "== 7/7 ArgoCD"
helm upgrade --install argocd argo/argo-cd -n argocd --create-namespace \
  -f k8s/argocd/values.yaml --wait

echo
echo "== Summary"
kubectl get storageclass
echo "Pods not Running/Completed (header only = good):"
kubectl get pods -A | grep -vE "Running|Completed" || true
echo "Pod count: $(kubectl get pods -A --no-headers | wc -l | tr -d ' ')"
kubectl api-resources --api-group=kafka.strimzi.io | head -2
echo "ArgoCD admin password:"
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
