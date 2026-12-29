#!/usr/bin/env bash
# 08 - GPU validation: Slurm GPU allocation, nvidia-smi, CUDA availability and a matrix multiply.
# Usage: scripts/08-validate-gpu.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source=lib/remote.sh
source "$(dirname "$0")/lib/remote.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd aws pcluster "$PYTHON"
run_remote "$ENV" gpu-validation "$REPO_ROOT/scripts/remote/gpu-check.sh" || die "GPU validation failed"
info "GPU validation passed"
