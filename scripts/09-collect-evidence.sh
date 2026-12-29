#!/usr/bin/env bash
# 09 - Collect evidence and (re)write the signed deployment manifest to the protected registry.
# Usage: scripts/09-collect-evidence.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source=lib/remote.sh
source "$(dirname "$0")/lib/remote.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd aws pcluster "$PYTHON"
BUCKET="$(registry_bucket)"
DEP="$(deployment_field "$ENV" deployment_id)"
[[ -n "${MANIFEST_SIGNING_KEY_ARN:-}" ]] || die "MANIFEST_SIGNING_KEY_ARN is not set"
COMMIT="${SOURCE_COMMIT_SHA:-$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)}"

if [[ "${SKIP_REMOTE_LOGS:-false}" != "true" ]]; then
  run_remote "$ENV" collect-logs "$REPO_ROOT/scripts/remote/collect-logs.sh" || warn "could not copy job logs"
fi
hpcdeploy collect-manifest --env "$ENV" --repository "PawanMude/hpc" --commit-sha "$COMMIT" --registry-bucket "$BUCKET"
hpcdeploy seal-manifest --env "$ENV" --registry-bucket "$BUCKET" --signing-key-arn "$MANIFEST_SIGNING_KEY_ARN"
hpcdeploy inventory --env "$ENV"
aws s3 sync "$REPO_ROOT/evidence/$ENV/" "s3://$BUCKET/evidence/$ENV/$DEP/pipeline/" --only-show-errors
aws s3 cp "$REPO_ROOT/reports/$ENV-actual-resource-inventory.md" "s3://$BUCKET/reports/$ENV/$DEP/actual-resource-inventory.md" --only-show-errors
info "evidence collected; manifest sealed at s3://$BUCKET/manifests/$ENV/$DEP/manifest.json"
