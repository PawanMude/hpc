#!/usr/bin/env bash
# Helper to run one of scripts/remote/*.sh on the head node with deployment variables set.
# shellcheck disable=SC2034

# run_remote <env> <evidence-name> <remote-script>
run_remote() {
  local env="$1" name="$2" remote="$3" tmp dep bucket
  dep="$(deployment_field "$env" deployment_id)"
  bucket="$(registry_bucket)"
  tmp="$(mktemp)"
  {
    echo "#!/bin/bash"
    echo "set -euo pipefail"
    printf 'export HPC_ENV=%q HPC_DEPLOYMENT_ID=%q HPC_BUCKET=%q HPC_REGION=%q\n' "$env" "$dep" "$bucket" "$EXPECTED_REGION"
    printf 'export HPC_WORKDIR=%q\n' "/fsx/hpc-validation/$dep"
    cat "$REPO_ROOT/scripts/remote/_prelude.sh"
    cat "$remote"
  } >"$tmp"
  local rc=0
  run_on_head "$env" "$name" "$tmp" || rc=$?
  rm -f "$tmp"
  return "$rc"
}
