#!/usr/bin/env bash
# Static validation used by GitHub Actions CI and the pipeline's StaticValidation stage.
# Read-only: never calls AWS.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"
step() { printf '\n==> %s\n' "$*"; }

step "bash -n (syntax)"
mapfile -t SH < <(find scripts workloads tests -name '*.sh' -type f | sort)
for f in "${SH[@]}"; do bash -n "$f"; done
echo "${#SH[@]} shell files OK"

step "ShellCheck"
shellcheck -x -P SCRIPTDIR scripts/*.sh scripts/lib/*.sh scripts/pipeline/*.sh tests/*.sh
shellcheck -s bash -e SC2154 scripts/remote/*.sh workloads/*.sh

step "yamllint"
yamllint -c .yamllint.yaml .

step "cfn-lint (CloudFormation templates)"
cfn-lint -r us-east-1 -- infrastructure/*/*.yaml

step "pipeline template generated from source of truth"
"$PY" scripts/lib/gen_pipeline.py --check

step "Python syntax"
"$PY" -m compileall -q hpcdeploy workloads tests scripts/lib

step "ParallelCluster configuration (offline schema, both environments)"
"$PY" - <<'PY'
from hpcdeploy import config, render
outputs = {"PublicSubnetId": "subnet-0aaaaaaaaaaaaaaa1", "PrivateSubnetId": "subnet-0aaaaaaaaaaaaaaa2",
           "LustreClientSecurityGroupId": "sg-0aaaaaaaaaaaaaaa1", "FileSystemId": "fs-0aaaaaaaaaaaaaaa1",
           "VpcCidr": "10.20.0.0/16"}
for env in ("staging", "production"):
    v = render.build_values(config.load(env), env, "1a2b3c4d-1111-4222-8333-444455556666",
                            "2026-12-29T18:00:00Z", outputs, "example-registry-bucket")
    render.validate_rendered(render.render(v), f"hpc-{env[:3]}-1a2b3c4d-cluster")
    print(f"{env}: cluster-config.yaml renders and passes the ParallelCluster 3 schema")
PY

step "Markdown and Mermaid"
"$PY" tests/lint_docs.py

echo
echo "static checks passed"
