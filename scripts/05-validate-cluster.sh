#!/usr/bin/env bash
# 05 - Validate the cluster: pcluster status, Slurm (sinfo/squeue/scontrol/sacct), head-node FSx mount.
# Usage: scripts/05-validate-cluster.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source=lib/remote.sh
source "$(dirname "$0")/lib/remote.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd aws pcluster "$PYTHON"
CLUSTER="$(deployment_field "$ENV" stacks.cluster)"
mkdir -p "$REPO_ROOT/evidence/$ENV"
pcluster describe-cluster -n "$CLUSTER" -r "$EXPECTED_REGION" >"$REPO_ROOT/evidence/$ENV/pcluster-describe-cluster.json"
pcluster describe-cluster-instances -n "$CLUSTER" -r "$EXPECTED_REGION" >"$REPO_ROOT/evidence/$ENV/pcluster-instances.json"
[[ "$(jq -r .clusterStatus "$REPO_ROOT/evidence/$ENV/pcluster-describe-cluster.json")" == CREATE_COMPLETE ]] \
  || die "cluster is not CREATE_COMPLETE"
run_remote "$ENV" cluster-check "$REPO_ROOT/scripts/remote/cluster-check.sh" || die "cluster validation failed"
info "cluster validation passed"
