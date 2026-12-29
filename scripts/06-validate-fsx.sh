#!/usr/bin/env bash
# 06 - Validate FSx for Lustre: mount on head and GPU node, cross-node read/write, permissions,
# lfs df / getstripe, and a small striped parallel-I/O test. No long benchmarks.
# Usage: scripts/06-validate-fsx.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
# shellcheck source=lib/remote.sh
source "$(dirname "$0")/lib/remote.sh"
ENV="${1:-}"; validate_env "$ENV"; enforce_region; require_cmd aws pcluster "$PYTHON"
run_remote "$ENV" fsx-validation "$REPO_ROOT/scripts/remote/fsx-check.sh" || die "FSx validation failed"
info "FSx validation passed"
