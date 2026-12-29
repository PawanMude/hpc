#!/usr/bin/env bash
# 03 - Create the independent FSx for Lustre file system (SCRATCH_2, 1,200 GiB) and the
# monitoring stack. ParallelCluster later mounts it by FileSystemId and never owns it.
# Usage: scripts/03-create-fsx.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ENV="${1:-}"; validate_env "$ENV"
enforce_region
require_cmd aws "$PYTHON" jq
STATE="$(state_dir "$ENV")"
[[ -f "$STATE/network-outputs.json" ]] || die "run 02-create-network.sh $ENV first"

"$PYTHON" - "$REPO_ROOT" "$ENV" >"$STATE/fsx-params.json" <<'PY'
import json, sys, yaml
root, env = sys.argv[1], sys.argv[2]
dep = json.load(open(f"{root}/state/{env}/deployment.json"))
net = json.load(open(f"{root}/state/{env}/network-outputs.json"))
cfg = yaml.safe_load(open(f"{root}/config/deployment-config.yaml"))
p = {"Environment": env, "DeploymentId": dep["deployment_id"], "CreationDate": dep["creation_date"],
     "NamePrefix": dep["name_prefix"], "VpcId": net["VpcId"], "SubnetId": net["PrivateSubnetId"],
     "LustreClientSecurityGroupId": net["LustreClientSecurityGroupId"],
     "DeploymentType": cfg["fsx"]["deployment_type"], "StorageCapacity": str(cfg["fsx"]["storage_capacity_gib"])}
print(json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, v in p.items()], indent=2))
PY

create_owned_stack "$ENV" fsx "$REPO_ROOT/infrastructure/fsx-lustre/fsx-lustre.yaml" "$STATE/fsx-params.json"
stack_outputs_json "$(deployment_field "$ENV" stacks.fsx)" "$STATE/fsx-outputs.json"
FS_ID="$(jq -r .FileSystemId "$STATE/fsx-outputs.json")"

wait_until 1800 30 "FSx $FS_ID AVAILABLE" bash -c \
  "[[ \"\$(aws fsx describe-file-systems --file-system-ids $FS_ID --query 'FileSystems[0].Lifecycle' --output text)\" == AVAILABLE ]]"
aws fsx describe-file-systems --file-system-ids "$FS_ID" --output json >"$STATE/fsx-describe.json"
jq -e --arg dep "$(deployment_field "$ENV" deployment_id)" \
  '.FileSystems[0] | (.Tags[] | select(.Key=="DeploymentId") | .Value) == $dep' "$STATE/fsx-describe.json" >/dev/null \
  || die "FSx $FS_ID is not tagged with this deployment id"
info "FSx $FS_ID available ($(jq -r '.FileSystems[0] | "\(.LustreConfiguration.DeploymentType) \(.StorageCapacity) GiB"' "$STATE/fsx-describe.json"))"

"$PYTHON" - "$REPO_ROOT" "$ENV" "$FS_ID" >"$STATE/monitoring-params.json" <<'PY'
import json, sys, yaml
root, env, fs = sys.argv[1:4]
dep = json.load(open(f"{root}/state/{env}/deployment.json"))
e = yaml.safe_load(open(f"{root}/config/{env}-config.yaml"))
p = {"Environment": env, "DeploymentId": dep["deployment_id"], "CreationDate": dep["creation_date"],
     "NamePrefix": dep["name_prefix"], "FileSystemId": fs,
     "MonthlyBudgetUsd": str(e["budget"]["monthly_budget_usd"]), "AlertEmail": e["budget"].get("alert_email") or ""}
print(json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, v in p.items()], indent=2))
PY
create_owned_stack "$ENV" monitoring "$REPO_ROOT/infrastructure/monitoring/monitoring.yaml" "$STATE/monitoring-params.json"
info "monitoring stack ready"
