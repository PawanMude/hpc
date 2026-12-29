#!/usr/bin/env bash
# 01 - Prerequisites: tools, identity, region, GPU quota and AZ/instance selection,
# deployment UUID generation and the conflict check. Creates no AWS resources.
# Usage: scripts/01-prerequisites.sh <staging|production>
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"

ENV="${1:-}"; validate_env "$ENV"
enforce_region
require_cmd aws "$PYTHON" pcluster node jq

PCLUSTER_EXPECTED="$("$PYTHON" -c 'import yaml;print(yaml.safe_load(open("'"$REPO_ROOT"'/config/deployment-config.yaml"))["parallelcluster_version"])')"
PCLUSTER_ACTUAL="$(pcluster version | jq -r .version)"
[[ "$PCLUSTER_ACTUAL" == "$PCLUSTER_EXPECTED" ]] \
  || die "pcluster $PCLUSTER_ACTUAL installed; this repository is pinned to $PCLUSTER_EXPECTED"

ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
info "account=$ACCOUNT region=$EXPECTED_REGION env=$ENV pcluster=$PCLUSTER_ACTUAL"

DEP="$(hpcdeploy new-deployment --env "$ENV")"
info "deployment id: $DEP"

# --- choose an AZ that offers the GPU type (and the head-node type) ---------------
mapfile -t GPU_TYPES < <("$PYTHON" -c '
import yaml; c=yaml.safe_load(open("'"$REPO_ROOT"'/config/deployment-config.yaml"))
print(c["gpu"]["preferred_instance_type"]); [print(t) for t in c["gpu"]["fallback_instance_types"]]')
mapfile -t HEAD_TYPES < <("$PYTHON" -c '
import yaml; c=yaml.safe_load(open("'"$REPO_ROOT"'/config/deployment-config.yaml"))
print(c["head_node"]["instance_type"]); [print(t) for t in c["head_node"]["fallback_instance_types"]]')

offered_azs() {
  aws ec2 describe-instance-type-offerings --location-type availability-zone \
    --filters "Name=instance-type,Values=$1" --query 'InstanceTypeOfferings[].Location' --output text | tr '\t' '\n' | sort
}

CHOSEN_GPU="" CHOSEN_AZ="" CHOSEN_HEAD=""
for gpu in "${GPU_TYPES[@]}"; do
  mapfile -t gpu_azs < <(offered_azs "$gpu")
  for az in "${gpu_azs[@]}"; do
    for head in "${HEAD_TYPES[@]}"; do
      if grep -qx "$az" < <(offered_azs "$head"); then
        CHOSEN_GPU="$gpu" CHOSEN_AZ="$az" CHOSEN_HEAD="$head"; break 3
      fi
    done
  done
  warn "$gpu is not offered together with a head-node type in any us-east-1 AZ; trying next fallback"
done
[[ -n "$CHOSEN_GPU" ]] || die "no configured NVIDIA GPU type is offered in us-east-1 with a head-node type"
if [[ "$CHOSEN_GPU" != "${GPU_TYPES[0]}" ]]; then
  warn "using documented GPU alternative $CHOSEN_GPU instead of ${GPU_TYPES[0]} (see README)"
fi
info "selected az=$CHOSEN_AZ gpu=$CHOSEN_GPU head=$CHOSEN_HEAD"

# --- GPU quota: Running On-Demand G and VT instances (vCPU) ------------------------
GPU_VCPUS="$(aws ec2 describe-instance-types --instance-types "$CHOSEN_GPU" --query 'InstanceTypes[0].VCpuInfo.DefaultVCpus' --output text)"
QUOTA="$(aws service-quotas get-service-quota --service-code ec2 --quota-code L-DB2E81BA \
          --query 'Quota.Value' --output text 2>/dev/null || echo unknown)"
if [[ "$QUOTA" == "unknown" ]]; then
  warn "could not read quota L-DB2E81BA (Running On-Demand G and VT instances); check it manually"
elif "$PYTHON" -c "import sys; sys.exit(0 if float('$QUOTA') >= $GPU_VCPUS else 1)"; then
  info "G/VT on-demand vCPU quota $QUOTA >= $GPU_VCPUS required"
else
  die "G/VT on-demand vCPU quota is $QUOTA; $GPU_VCPUS needed for $CHOSEN_GPU. Request an increase for L-DB2E81BA in us-east-1."
fi

# FSx for Lustre needs its service-linked role; it is created on first use by FSx.
cat >"$(state_dir "$ENV")/instance-choice.json" <<JSON
{"availability_zone": "$CHOSEN_AZ", "gpu_instance_type": "$CHOSEN_GPU", "head_node_instance_type": "$CHOSEN_HEAD",
 "gpu_vcpu_quota": "$QUOTA", "account_id": "$ACCOUNT", "pcluster_version": "$PCLUSTER_ACTUAL"}
JSON

hpcdeploy conflict-check --env "$ENV" || die "conflict check failed; see reports/$ENV-conflict-report.md"
info "prerequisites complete for $ENV ($DEP)"
