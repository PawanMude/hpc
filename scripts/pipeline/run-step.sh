#!/usr/bin/env bash
# Dispatcher for aws-hpc-deploy-pipeline CodeBuild actions. STEP selects the work.
# State (deployment IDs, stack outputs) is carried between stages through the protected
# registry under state/<pipeline-execution-id>/, never through Git.
set -euo pipefail
# shellcheck source=../lib/common.sh
source "$(dirname "$0")/../lib/common.sh"

STEP="${1:?usage: run-step.sh <step>}"
ENVIRONMENT="${ENVIRONMENT:-}"
EXEC_ID="${PIPELINE_EXECUTION_ID:-local}"
S="$REPO_ROOT/scripts"
enforce_region

# Steps on the static CodeBuild project have no access to the registry's state/ prefix.
uses_state() {
  case "$STEP" in
    static-validation|security-checks|infrastructure-tests) return 1 ;;
    production-readiness) [[ "$(staging_enabled)" == "true" ]] ;;
    *) return 0 ;;
  esac
}
staging_enabled() {
  "$PYTHON" -c "import sys; sys.path.insert(0, '$REPO_ROOT'); from hpcdeploy.config import staging_enabled; print(str(staging_enabled()).lower())"
}

pull_state() {
  [[ "$EXEC_ID" == "local" ]] && return 0
  uses_state || return 0
  aws s3 sync "s3://$(registry_bucket)/state/$EXEC_ID/" "$REPO_ROOT/state/" --only-show-errors || true
}
push_state() {
  [[ "$EXEC_ID" == "local" ]] && return 0
  uses_state || return 0
  aws s3 sync "$REPO_ROOT/state/" "s3://$(registry_bucket)/state/$EXEC_ID/" --only-show-errors
}
trap push_state EXIT

static_validation() {
  bash "$REPO_ROOT/tests/run-static-checks.sh"
}
security_checks() {
  "$PYTHON" "$REPO_ROOT/tests/security/scan_secrets.py" "$REPO_ROOT"
  "$PYTHON" -m pytest -q "$REPO_ROOT/tests/security" --junitxml="$REPO_ROOT/reports/junit-security.xml"
}
infrastructure_tests() {
  "$PYTHON" -m pytest -q "$REPO_ROOT/tests/unit" "$REPO_ROOT/tests/ownership" "$REPO_ROOT/tests/integration" \
    --junitxml="$REPO_ROOT/reports/junit-infra.xml"
  local t
  for t in "$REPO_ROOT"/infrastructure/*/*.yaml; do
    aws cloudformation validate-template --template-body "file://$t" >/dev/null
    info "validate-template OK: ${t#"$REPO_ROOT"/}"
  done
}

pull_state
case "$STEP" in
  static-validation)     static_validation ;;
  security-checks)       security_checks ;;
  infrastructure-tests)  infrastructure_tests ;;
  deploy)
    validate_env "$ENVIRONMENT"
    if [[ "$ENVIRONMENT" == "production" ]]; then
      # Fail closed unless a person approved ProductionDeploymentApproval in this same pipeline run.
      (cd "$REPO_ROOT" && PIPELINE_EXECUTION_ID="$EXEC_ID" "$PYTHON" -m hpcdeploy.pipeline verify-production-approval)
    fi
    "$S/01-prerequisites.sh" "$ENVIRONMENT"
    "$S/10-generate-cost-report.sh" "$ENVIRONMENT" --gate      # pre-deployment budget gate
    "$S/02-create-network.sh" "$ENVIRONMENT"
    "$S/03-create-fsx.sh" "$ENVIRONMENT"
    "$S/04-deploy-cluster.sh" "$ENVIRONMENT"
    SKIP_REMOTE_LOGS=true "$S/09-collect-evidence.sh" "$ENVIRONMENT"   # first signed manifest
    ;;
  validate-cluster)      "$S/05-validate-cluster.sh" "$ENVIRONMENT" ;;
  slurm-workload)        "$S/07-submit-sample-job.sh" "$ENVIRONMENT" ;;
  fsx-validation)        "$S/06-validate-fsx.sh" "$ENVIRONMENT" ;;
  gpu-validation)        "$S/08-validate-gpu.sh" "$ENVIRONMENT" ;;
  collect-evidence)      "$S/09-collect-evidence.sh" "$ENVIRONMENT" ;;
  cost-report)           "$S/10-generate-cost-report.sh" "$ENVIRONMENT" ;;
  teardown-readiness)    (cd "$REPO_ROOT" && "$PYTHON" -m hpcdeploy.pipeline teardown-readiness) ;;
  trigger-staging-destroy) (cd "$REPO_ROOT" && "$PYTHON" -m hpcdeploy.pipeline trigger-staging-destroy) ;;
  production-readiness)
    (cd "$REPO_ROOT" && "$PYTHON" -m hpcdeploy.pipeline production-readiness)
    OFFLINE_PRICING=false "$S/10-generate-cost-report.sh" production
    ;;
  validate-all)
    for step in 05-validate-cluster 06-validate-fsx 07-submit-sample-job 08-validate-gpu; do
      "$S/$step.sh" "$ENVIRONMENT"
    done
    ;;
  final-evidence)
    "$S/09-collect-evidence.sh" "$ENVIRONMENT"
    "$S/10-generate-cost-report.sh" "$ENVIRONMENT"
    info "production remains running; terminate it only through aws-hpc-production-destroy-pipeline (hpc-terminate)"
    ;;
  *) die "unknown STEP '$STEP'" ;;
esac
export STEP_RESULT="ok"
