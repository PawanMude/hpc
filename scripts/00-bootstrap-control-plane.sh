#!/usr/bin/env bash
# 00 - ONE-TIME control-plane bootstrap, run by an administrator (never by CI or the pipeline).
# Creates: manifest registry + KMS keys + artifact bucket + GitHub connection, IAM roles,
# CodeBuild projects and aws-hpc-deploy-pipeline. These resources are protected from
# environment termination. Requires: AdminRoleArn of the human administrator.
# Usage: ADMIN_ROLE_ARN=arn:aws:iam::<acct>:role/<admin> scripts/00-bootstrap-control-plane.sh
set -euo pipefail
# shellcheck source=lib/common.sh
source "$(dirname "$0")/lib/common.sh"
enforce_region
require_cmd aws
: "${ADMIN_ROLE_ARN:?set ADMIN_ROLE_ARN to the administrator role allowed to manage the registry}"
I="$REPO_ROOT/infrastructure"
TAGS=(Project=aws-hpc-parallelcluster Component=control-plane Protected=true)

deploy() { # <stack> <template> [params...]
  local stack="$1" template="$2"; shift 2
  local extra=()
  if (( $# > 0 )); then extra=(--parameter-overrides "$@"); fi
  aws cloudformation deploy --stack-name "$stack" --template-file "$template" \
    --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset --tags "${TAGS[@]}" "${extra[@]}"
  aws cloudformation update-termination-protection --stack-name "$stack" --enable-termination-protection >/dev/null
}
out() { aws cloudformation describe-stacks --stack-name "$1" --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue | [0]" --output text; }

deploy aws-hpc-control-plane-registry "$I/control-plane/manifest-registry.yaml" "AdminRoleArn=$ADMIN_ROLE_ARN"
R=aws-hpc-control-plane-registry
REG="$(out $R RegistryBucketName)"; ART="$(out $R ArtifactBucketName)"; KEY="$(out $R RegistryKeyArn)"
MSK="$(out $R ManifestSigningKeyArn)"; TSK="$(out $R TeardownSigningKeyArn)"; CONN="$(out $R GitHubConnectionArn)"

deploy aws-hpc-control-plane-iam "$I/iam/control-plane-iam.yaml" \
  "RegistryBucketName=$REG" "RegistryKeyArn=$KEY" "ManifestSigningKeyArn=$MSK" "TeardownSigningKeyArn=$TSK" \
  "ArtifactBucketName=$ART" "CodeConnectionArn=$CONN"
IAM=aws-hpc-control-plane-iam

deploy aws-hpc-control-plane-codebuild "$I/codebuild/codebuild-projects.yaml" \
  "StaticCheckRoleArn=$(out $IAM StaticCheckRoleArn)" "DeployRoleArn=$(out $IAM DeployRoleArn)" \
  "ValidateRoleArn=$(out $IAM ValidateRoleArn)" "TeardownTriggerRoleArn=$(out $IAM TeardownTriggerRoleArn)" \
  "RegistryBucketName=$REG" "RegistryKeyArn=$KEY" "ManifestSigningKeyArn=$MSK" "TeardownSigningKeyArn=$TSK"

deploy aws-hpc-control-plane-pipeline "$I/codepipeline/deploy-pipeline.yaml" \
  "PipelineServiceRoleArn=$(out $IAM PipelineServiceRoleArn)" "ArtifactBucketName=$ART" \
  "RegistryKeyArn=$KEY" "CodeConnectionArn=$CONN"

info "control plane ready. Next: complete the GitHub connection $CONN in the console (it starts PENDING)."
info "Registry bucket: $REG"
