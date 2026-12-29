#!/usr/bin/env bash
# Shared helpers for the creation scripts. Source this file; do not execute it.
# shellcheck disable=SC2034

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
readonly REPO_ROOT
readonly EXPECTED_REGION="us-east-1"
readonly PROJECT="aws-hpc-parallelcluster"
PYTHON="${PYTHON:-python3}"

log() {
  local level="$1"; shift
  printf 'ts=%s level=%s script=%s msg="%s"\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$level" \
    "$(basename "${BASH_SOURCE[2]:-$0}")" "$*" >&2
}
info() { log INFO "$@"; }
warn() { log WARN "$@"; }
die() { log ERROR "$@"; exit 1; }

require_cmd() {
  local cmd
  for cmd in "$@"; do
    command -v "$cmd" >/dev/null 2>&1 || die "required command not found: $cmd"
  done
}

# validate_env <env>: only staging or production are accepted.
validate_env() {
  case "${1:-}" in
    staging|production) ;;
    *) die "environment must be 'staging' or 'production' (got '${1:-}')" ;;
  esac
}

# The region is never changed silently: every script pins it and checks the CLI agrees.
enforce_region() {
  export AWS_REGION="$EXPECTED_REGION" AWS_DEFAULT_REGION="$EXPECTED_REGION"
  local configured
  configured="$(aws configure get region 2>/dev/null || true)"
  if [[ -n "$configured" && "$configured" != "$EXPECTED_REGION" ]]; then
    warn "AWS CLI profile region is $configured; overriding with $EXPECTED_REGION for this run"
  fi
}

# retry <attempts> <base-delay-seconds> <command...>: exponential backoff for transient failures.
retry() {
  local attempts="$1" delay="$2" n=1
  shift 2
  until "$@"; do
    if (( n >= attempts )); then
      log ERROR "command failed after $n attempts: $*"
      return 1
    fi
    warn "attempt $n failed; retrying in ${delay}s: $*"
    sleep "$delay"
    delay=$(( delay * 2 ))
    n=$(( n + 1 ))
  done
}

# wait_until <timeout-seconds> <interval-seconds> <description> <command...>
wait_until() {
  local timeout="$1" interval="$2" what="$3" start
  shift 3
  start=$(date +%s)
  until "$@"; do
    if (( $(date +%s) - start > timeout )); then
      die "timed out after ${timeout}s waiting for: $what"
    fi
    sleep "$interval"
  done
}

hpcdeploy() { (cd "$REPO_ROOT" && "$PYTHON" -m hpcdeploy "$@"); }

state_dir() { local d="$REPO_ROOT/state/$1"; mkdir -p "$d"; printf '%s' "$d"; }

# deployment_field <env> <dotted.field>
deployment_field() { hpcdeploy show --env "$1" "$2"; }

registry_bucket() {
  [[ -n "${REGISTRY_BUCKET:-}" ]] || die "REGISTRY_BUCKET is not set (manifest registry bucket name)"
  printf '%s' "$REGISTRY_BUCKET"
}

# stack_status <stack-name>: prints status or NONE.
stack_status() {
  aws cloudformation describe-stacks --stack-name "$1" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE
}

# stack_deployment_id <stack-name>: the DeploymentId tag on an existing stack.
stack_deployment_id() {
  aws cloudformation describe-stacks --stack-name "$1" \
    --query "Stacks[0].Tags[?Key=='DeploymentId'].Value | [0]" --output text
}

# create_owned_stack <env> <key> <template> <param-file>
# Creates a new stack, or reuses one only if it carries this deployment's DeploymentId.
create_owned_stack() {
  local env="$1" key="$2" template="$3" params="$4" name dep status
  name="$(deployment_field "$env" "stacks.$key")"
  dep="$(deployment_field "$env" deployment_id)"
  status="$(stack_status "$name")"
  if [[ "$status" != "NONE" ]]; then
    if [[ "$(stack_deployment_id "$name")" != "$dep" ]]; then
      die "stack $name exists but is not owned by deployment $dep - refusing to adopt it (conflict)"
    fi
    case "$status" in
      CREATE_COMPLETE|UPDATE_COMPLETE) info "stack $name already complete for $dep; skipping (idempotent)"; return 0 ;;
      *) die "stack $name is in state $status; resolve it (hpc-terminate can remove failed stacks) before retrying" ;;
    esac
  fi
  info "creating stack $name from $template"
  retry 3 10 aws cloudformation create-stack \
    --stack-name "$name" \
    --template-body "file://$template" \
    --parameters "file://$params" \
    --tags "$(tags_json "$env")" \
    --on-failure ROLLBACK \
    --enable-termination-protection >/dev/null
  info "waiting for $name (CREATE_COMPLETE)"
  aws cloudformation wait stack-create-complete --stack-name "$name" \
    || die "stack $name failed to create; see CloudFormation events"
}

# tags_json <env>: CloudFormation tag list JSON.
tags_json() {
  "$PYTHON" - "$(state_dir "$1")/deployment.json" <<'PY'
import json, sys
tags = json.load(open(sys.argv[1]))["tags"]
print(json.dumps([{"Key": k, "Value": v} for k, v in sorted(tags.items())]))
PY
}

# stack_outputs_json <stack-name> <out-file>
stack_outputs_json() {
  aws cloudformation describe-stacks --stack-name "$1" --output json \
    | "$PYTHON" -c 'import json,sys; s=json.load(sys.stdin)["Stacks"][0]; print(json.dumps({o["OutputKey"]:o["OutputValue"] for o in s.get("Outputs",[])}, indent=2))' >"$2"
}

# head_node_id <env>: verified head-node instance ID for this deployment.
head_node_id() {
  local env="$1" cluster dep id tag
  cluster="$(deployment_field "$env" stacks.cluster)"
  dep="$(deployment_field "$env" deployment_id)"
  id="$(pcluster describe-cluster-instances -n "$cluster" -r "$EXPECTED_REGION" --node-type HeadNode \
        --query 'instances[0].instanceId' | tr -d '"')"
  [[ "$id" =~ ^i-[0-9a-f]+$ ]] || die "could not find head node for $cluster"
  tag="$(aws ec2 describe-tags --filters "Name=resource-id,Values=$id" "Name=key,Values=DeploymentId" \
         --query 'Tags[0].Value' --output text)"
  [[ "$tag" == "$dep" ]] || die "head node $id is not tagged with deployment $dep - refusing to run commands on it"
  printf '%s' "$id"
}

# run_on_head <env> <evidence-name> <script-file>: runs a script on the head node via SSM,
# stores stdout/stderr in evidence/<env>/ and the registry, returns the remote exit status.
run_on_head() {
  local env="$1" name="$2" script="$3" instance dep bucket cmd_id status out_dir params
  instance="$(head_node_id "$env")"
  dep="$(deployment_field "$env" deployment_id)"
  bucket="$(registry_bucket)"
  out_dir="$REPO_ROOT/evidence/$env"
  mkdir -p "$out_dir"
  params="$(mktemp)"
  "$PYTHON" - "$script" >"$params" <<'PY'
import json, sys
print(json.dumps({"commands": open(sys.argv[1]).read().splitlines(), "executionTimeout": ["3600"]}))
PY
  cmd_id="$(aws ssm send-command \
      --instance-ids "$instance" \
      --document-name AWS-RunShellScript \
      --comment "$PROJECT $env $name" \
      --parameters "file://$params" \
      --output-s3-bucket-name "$bucket" \
      --output-s3-key-prefix "evidence/$env/$dep/ssm/$name" \
      --timeout-seconds 600 \
      --query 'Command.CommandId' --output text)"
  rm -f "$params"
  info "SSM command $cmd_id ($name) sent to $instance"
  local start
  start=$(date +%s)
  while :; do
    status="$(aws ssm get-command-invocation --command-id "$cmd_id" --instance-id "$instance" \
              --query Status --output text 2>/dev/null || echo Pending)"
    case "$status" in
      Success|Failed|Cancelled|TimedOut|Cancelling) break ;;
    esac
    (( $(date +%s) - start > 3700 )) && die "SSM command $cmd_id did not finish in time"
    sleep 10
  done
  aws ssm get-command-invocation --command-id "$cmd_id" --instance-id "$instance" \
    --query StandardOutputContent --output text >"$out_dir/$name.stdout.txt" || true
  aws ssm get-command-invocation --command-id "$cmd_id" --instance-id "$instance" \
    --query StandardErrorContent --output text >"$out_dir/$name.stderr.txt" || true
  info "SSM command $cmd_id finished with status $status (evidence/$env/$name.stdout.txt)"
  [[ "$status" == "Success" ]]
}
