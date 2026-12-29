#!/usr/bin/env bash
# 04 - Render the ParallelCluster configuration with the real FSx file-system ID, validate it
# (schema offline, then `pcluster create-cluster --dryrun true`), and create the cluster.
# Usage: scripts/04-deploy-cluster.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ENV="${1:-}"; validate_env "$ENV"
enforce_region
require_cmd aws "$PYTHON" pcluster jq
STATE="$(state_dir "$ENV")"
[[ -f "$STATE/fsx-outputs.json" ]] || die "run 03-create-fsx.sh $ENV first"
BUCKET="$(registry_bucket)"
CLUSTER="$(deployment_field "$ENV" stacks.cluster)"
DEP="$(deployment_field "$ENV" deployment_id)"

# Workload scripts and the node bootstrap check are read by the head node from the registry.
aws s3 sync "$REPO_ROOT/workloads/" "s3://$BUCKET/artifacts/$ENV/$DEP/workloads/" --only-show-errors

CONFIG="$(hpcdeploy render-cluster-config --env "$ENV" \
  --network-outputs "$STATE/network-outputs.json" --fsx-outputs "$STATE/fsx-outputs.json" \
  --registry-bucket "$BUCKET")"
info "rendered $CONFIG"

STATUS="$(pcluster describe-cluster -n "$CLUSTER" -r "$EXPECTED_REGION" --query clusterStatus 2>/dev/null | tr -d '"' || echo NONE)"
if [[ "$STATUS" == "CREATE_COMPLETE" ]]; then
  TAG="$(aws cloudformation describe-stacks --stack-name "$CLUSTER" --query "Stacks[0].Tags[?Key=='DeploymentId'].Value | [0]" --output text)"
  [[ "$TAG" == "$DEP" ]] || die "cluster $CLUSTER exists but belongs to another deployment - refusing"
  info "cluster $CLUSTER already CREATE_COMPLETE (idempotent re-run)"
  exit 0
elif [[ "$STATUS" != "NONE" && -n "$STATUS" ]]; then
  die "cluster $CLUSTER is in state $STATUS; resolve before retrying"
fi

info "pcluster dry run (AWS-side validators: subnets, FSx security-group ports, quotas)"
pcluster create-cluster -n "$CLUSTER" -c "$CONFIG" -r "$EXPECTED_REGION" --dryrun true \
  | tee "$STATE/pcluster-dryrun.json"

info "creating cluster $CLUSTER"
pcluster create-cluster -n "$CLUSTER" -c "$CONFIG" -r "$EXPECTED_REGION" --rollback-on-failure true \
  | tee "$STATE/pcluster-create.json"

cluster_done() {
  local s
  s="$(pcluster describe-cluster -n "$CLUSTER" -r "$EXPECTED_REGION" --query clusterStatus | tr -d '"')"
  info "cluster status: $s"
  case "$s" in
    CREATE_COMPLETE) return 0 ;;
    CREATE_FAILED|ROLLBACK_COMPLETE|ROLLBACK_FAILED|DELETE_*) die "cluster creation failed: $s (see pcluster get-cluster-stack-events)" ;;
    *) return 1 ;;
  esac
}
wait_until 3600 60 "cluster $CLUSTER CREATE_COMPLETE" cluster_done
pcluster describe-cluster -n "$CLUSTER" -r "$EXPECTED_REGION" >"$STATE/cluster-describe.json"
info "cluster $CLUSTER is ready"
