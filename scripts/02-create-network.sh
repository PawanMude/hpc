#!/usr/bin/env bash
# 02 - Create the dedicated environment network (VPC, subnets, IGW, NAT, routes, Lustre client SG).
# Usage: scripts/02-create-network.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ENV="${1:-}"; validate_env "$ENV"
enforce_region
require_cmd aws "$PYTHON"
STATE="$(state_dir "$ENV")"
[[ -f "$STATE/instance-choice.json" ]] || die "run 01-prerequisites.sh $ENV first"

"$PYTHON" - "$REPO_ROOT" "$ENV" >"$STATE/network-params.json" <<'PY'
import json, sys, yaml
root, env = sys.argv[1], sys.argv[2]
dep = json.load(open(f"{root}/state/{env}/deployment.json"))
choice = json.load(open(f"{root}/state/{env}/instance-choice.json"))
e = yaml.safe_load(open(f"{root}/config/{env}-config.yaml"))
p = {"Environment": env, "DeploymentId": dep["deployment_id"], "CreationDate": dep["creation_date"],
     "NamePrefix": dep["name_prefix"], "AvailabilityZone": choice["availability_zone"],
     "VpcCidr": e["vpc_cidr"], "PublicSubnetCidr": e["public_subnet_cidr"],
     "PrivateSubnetCidr": e["private_subnet_cidr"],
     "EnableNatGateway": "true" if e.get("enable_nat_gateway", True) else "false"}
print(json.dumps([{"ParameterKey": k, "ParameterValue": v} for k, v in p.items()], indent=2))
PY

create_owned_stack "$ENV" network "$REPO_ROOT/infrastructure/network/network.yaml" "$STATE/network-params.json"
stack_outputs_json "$(deployment_field "$ENV" stacks.network)" "$STATE/network-outputs.json"
info "network ready: $(jq -c '{VpcId, PublicSubnetId, PrivateSubnetId, NatGatewayId}' "$STATE/network-outputs.json")"
