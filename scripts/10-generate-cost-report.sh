#!/usr/bin/env bash
# 10 - Cost estimates from the live AWS Price List API (falls back to the dated snapshot, loudly),
# plus the pre-deployment budget gate for one environment.
# Usage: scripts/10-generate-cost-report.sh <staging|production> [--gate]
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd "$PYTHON"
LIVE=(--live)
[[ "${OFFLINE_PRICING:-false}" == "true" ]] && LIVE=()
hpcdeploy cost-report "${LIVE[@]}"
if [[ "${2:-}" == "--gate" ]]; then
  APPROVED=()
  [[ "${BUDGET_APPROVED:-false}" == "true" ]] && APPROVED=(--approved)
  hpcdeploy budget-gate --env "$ENV" "${LIVE[@]}" "${APPROVED[@]}" || die "budget gate blocked $ENV deployment"
fi
if [[ -n "${REGISTRY_BUCKET:-}" && -f "$REPO_ROOT/state/$ENV/deployment.json" ]]; then
  DEP="$(deployment_field "$ENV" deployment_id)"
  aws s3 cp "$REPO_ROOT/reports/" "s3://$REGISTRY_BUCKET/reports/$ENV/$DEP/" --recursive --exclude '*' --include '*cost*' --only-show-errors
fi
info "cost reports written to reports/"
