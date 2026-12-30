# Architecture decisions

Each decision records what was chosen, why, and what was verified against AWS documentation
on 2026-12-29. Diagrams: [hpc-architecture.mmd](hpc-architecture.mmd),
[cicd-architecture.mmd](cicd-architecture.mmd), [deployment-lifecycle.mmd](deployment-lifecycle.mmd).

## AD-1 One IaC framework: AWS CloudFormation

All environment and control-plane resources are CloudFormation templates. ParallelCluster 3
itself deploys the cluster as a CloudFormation stack (`pcluster create-cluster`), so the whole
estate is CloudFormation and every resource is traceable to a stack ID recorded in the manifest.
Templates are linted with `cfn-lint` and validated with `aws cloudformation validate-template`.

## AD-2 FSx for Lustre has its own lifecycle

* Created by `infrastructure/fsx-lustre/fsx-lustre.yaml`, before the cluster.
* `DeletionPolicy: Retain` and `UpdateReplacePolicy: Retain`: deleting the stack by mistake never
  deletes data. Only hpc-terminate deletes the exact file-system ID after ownership checks and approval.
* The cluster references it with `SharedStorage[].FsxLustreSettings.FileSystemId` only. The
  ParallelCluster guide (SharedStorage section) states that with `FileSystemId` only `MountDir` and
  `FileSystemId` are used and `StorageCapacity` must not be set; the 3.16.4 schema rejects
  `StorageCapacity` with an existing file system (covered by a unit test). ParallelCluster does not
  create or delete external storage.
* The creation pipeline's deploy role has an explicit `Deny` on `fsx:DeleteFileSystem`.

## AD-3 FSx sizing and encryption

* `SCRATCH_2`, SSD, 1,200 GiB. The FSx `CreateFileSystem` API reference allows 1,200 GiB, 2,400 GiB
  and then 2,400 GiB increments for `SCRATCH_2`.
* At rest: SCRATCH types are always encrypted with the FSx service KMS key (`KmsKeyId` is only
  accepted for PERSISTENT types).
* In transit: Scratch 2 encrypts data in transit automatically when clients support EC2 encryption
  in transit. g4dn supports it; t3 does not. The head node is therefore **t8i.medium**
  ($0.04992/h, supports in-transit encryption) instead of t3.medium ($0.0416/h), with c7i-flex.large
  and c6i.large as fallbacks.
* SCRATCH_2 is temporary storage. Production here is a demonstration environment and must not
  hold irreplaceable data. For durable data use `PERSISTENT_2` (see README "Durable storage").

## AD-4 Network

* One VPC per environment, one public and one private subnet in a single AZ chosen by
  `01-prerequisites.sh` from `describe-instance-type-offerings` so that the GPU type and the
  head-node type are both offered there. FSx and the GPU node share that AZ (no cross-AZ traffic).
* Head node in the public subnet with a public IP for outbound access (SSM, packages). No SSH key
  pair; ParallelCluster always creates an SSH ingress rule on its head-node security group, so
  `Ssh.AllowedIps` is set to the VPC CIDR. Operators use SSM Session Manager.
* GPU node in the private subnet behind one NAT Gateway. `enable_nat_gateway: false` is a cheaper
  documented alternative that places the GPU queue in the public subnet.
* Free S3 gateway endpoint keeps artifact and evidence traffic off the NAT Gateway.

## AD-5 Lustre security groups (least privilege)

* `LustreClientSecurityGroup` (network stack) is attached to the head node and the GPU queue as an
  `AdditionalSecurityGroup`; ParallelCluster still manages its own node security groups.
* `FsxSecurityGroup` allows only TCP 988 and 1018-1023, inbound and outbound, to itself and to the
  client security group. The FSx Lustre guide lists 988 and 1018-1023; the ParallelCluster guide asks
  for 988, 1021, 1022 and 1023, which are inside that range. The default allow-all egress is removed.
* ParallelCluster's `ExistingFsxNetworkingValidator` checks port 988 inbound and outbound against
  the cluster's security groups, including additional ones, so `--dryrun true` validates this.

## AD-6 GPU

* `g4dn.xlarge` (1x NVIDIA T4, 4 vCPU, $0.526/h) is the cheapest full-GPU NVIDIA instance in
  us-east-1 in the 2026-12-29 price list. Fallbacks in order: g4dn.2xlarge ($0.752), g6.xlarge
  ($0.8048), g5.xlarge ($1.006). `g6f.xlarge` ($0.2375) was rejected: it is a 1/8 fractional GPU.
* `MinCount: 0` so the node scales to zero after `ScaledownIdletime`. Quota L-DB2E81BA
  ("Running On-Demand G and VT instances") must allow at least 4 vCPUs.
* ParallelCluster configures Slurm GRES for NVIDIA GPUs on supported instance types; the GPU job
  requests `--gres=gpu:1` and fails if `CUDA_VISIBLE_DEVICES` is not set.

## AD-7 Ownership and manifests

* Every environment gets an independently generated UUIDv4 `DeploymentId`; names use
  `hpc-<stg|prd>-<first 8 hex>` so environments and repeated runs never collide.
* Before creating anything, `conflict-check` stops if a stack name exists or any resource already
  carries the DeploymentId. Existing stacks are only reused when their `DeploymentId` tag matches.
* Environment stacks are created with termination protection; hpc-terminate turns it off only for
  verified stacks.
* The manifest (contract in [../contracts/manifest-v1.md](../contracts/manifest-v1.md)) is canonical
  JSON with a SHA-256 checksum and a KMS HMAC. The deploy role can `GenerateMac` with the manifest key;
  termination roles can only `VerifyMac` it and sign teardown reports with a separate key, so neither
  side can forge the other's records.

## AD-8 Pipeline

* CodePipeline V2, `ExecutionMode: QUEUED`, `DetectChanges: false`: pipelines only start when an
  operator starts them, because every run creates billable infrastructure.
* `pipeline.staging_enabled` in `config/deployment-config.yaml` picks one of two generated shapes.
  It is `false` for now to keep the proof of concept cheap: 9 stages, production readiness only
  records the commit, and production is the first real deployment. With `true` the pipeline has 19
  stages and production waits for a validated and fully terminated staging run.
* Production deployment always sits right after a CodePipeline manual approval stage, and the deploy
  step itself fails closed unless that approval succeeded in the same execution
  (`codepipeline:ListActionExecutions`, scoped to this pipeline).
* All build stages consume the same `SourceArtifact`, so production deploys the identical commit that
  passed the earlier stages; with staging on, production readiness also compares the commit SHA in
  the staging manifest.
* With staging on, stage 14 starts `aws-hpc-staging-destroy-pipeline` with V2 pipeline variables
  (`EXPECTED_DEPLOYMENT_ID`) and watches it for up to 55 minutes; re-running the stage resumes watching
  the same execution, so CodeBuild does not bill for hours while a human approves.
* The budget gate fails the deploy stage when the estimate for the planned runtime exceeds the
  configured limit, unless the run was started with the pipeline variable `BUDGET_APPROVED=true`.

## AD-9 Things deliberately left out

No EFS, no extra EBS shared volumes, no Spot (interruptions would make validation flaky), no
dashboards (cost), no FSx backups (SCRATCH_2 does not support them), no login nodes, no DCV.
