#!/usr/bin/env bash
# 07 - Submit the sample Slurm job (reads /fsx input, writes /fsx output, records status and time).
# Usage: scripts/07-submit-sample-job.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source=lib/remote.sh
source "$(dirname "$0")/lib/remote.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd aws pcluster "$PYTHON"
run_remote "$ENV" slurm-sample-job "$REPO_ROOT/scripts/remote/slurm-job.sh" || die "sample Slurm job failed"
info "sample Slurm job passed"
