# AWS HPC proof of concept: ParallelCluster, Slurm, FSx for Lustre and one NVIDIA GPU node

This repository **creates** a small, production-oriented HPC environment on AWS in `us-east-1`:

* AWS ParallelCluster 3.16.4 with the Slurm scheduler
* Amazon FSx for Lustre `SCRATCH_2`, 1,200 GiB, mounted at `/fsx`, with its **own independent lifecycle**
* One NVIDIA GPU compute node (`g4dn.xlarge`, 1x T4) that scales to zero when idle
* A dedicated VPC per environment (staging and production). **Staging is switched off for now** to
  keep the proof of concept cheap, so the pipeline goes straight to production (see
  [Skipping staging](#skipping-staging))
* Sample Slurm, FSx and GPU workloads, signed deployment manifests, evidence and cost reports
* GitHub Actions for CI and AWS CodePipeline/CodeBuild for CD

Termination lives in a separate repository: **[PawanMude/hpc-terminate](https://github.com/PawanMude/hpc-terminate)**.
This repository contains no destruction scripts (a test enforces it).

> **Status:** code, templates and offline tests are complete. Nothing has been deployed to AWS yet.
> With staging switched off, the first real deployment is production. It needs an AWS account
> connection, GPU quota and an explicit approval. See [Deploying](#deploying).

## Contents

1. [HPC architecture](#hpc-architecture)
2. [ParallelCluster and Slurm](#parallelcluster-and-slurm)
3. [FSx for Lustre](#fsx-for-lustre)
4. [GPU configuration](#gpu-configuration)
5. [Networking and security](#networking-and-security)
6. [CI/CD](#cicd)
7. [Deployment lifecycle](#deployment-lifecycle)
8. [Deploying](#deploying)
9. [Workloads](#workloads)
10. [Testing and evidence](#testing-and-evidence)
11. [Cost estimates](#cost-estimates)
12. [Deployment manifests](#deployment-manifests)
13. [Repository layout](#repository-layout)

## HPC architecture

```mermaid
flowchart LR
    subgraph AWS["AWS account - us-east-1"]
        subgraph VPC["Dedicated VPC per environment (10.20.0.0/16 staging, 10.30.0.0/16 production)"]
            subgraph PUB["Public subnet (GPU-capable AZ)"]
                HEAD["Head node t8i.medium<br/>Slurm controller<br/>SSM, no SSH key"]
                NAT["NAT Gateway + EIP"]
            end
            subgraph PRIV["Private subnet (same AZ)"]
                GPU["GPU compute node g4dn.xlarge<br/>1x NVIDIA T4, Slurm queue gpu<br/>MinCount 0, MaxCount 1"]
                FSX[("FSx for Lustre SCRATCH_2<br/>1,200 GiB, mounted at /fsx<br/>own CloudFormation stack")]
            end
            S3EP["S3 gateway endpoint"]
        end
        IGW["Internet Gateway"]
        CW["CloudWatch Logs, alarm, AWS Budgets"]
        REG[("Manifest registry S3<br/>KMS-encrypted, versioned")]
    end
    HEAD -- "TCP 988, 1018-1023" --> FSX
    GPU -- "TCP 988, 1018-1023" --> FSX
    HEAD -- "Slurm" --> GPU
    GPU --> NAT --> IGW
    HEAD --> IGW
    HEAD --> S3EP --> REG
    GPU --> S3EP
    HEAD --> CW
```

Each environment is built from separate CloudFormation stacks with distinct names
(`hpc-<stg|prd>-<first 8 hex of DeploymentId>-<network|fsx|monitoring|cluster>`):

| Stack | Template | Owns |
|---|---|---|
| network | [infrastructure/network/network.yaml](infrastructure/network/network.yaml) | VPC, subnets, IGW, NAT Gateway + EIP, route tables, S3 gateway endpoint, Lustre client SG |
| fsx | [infrastructure/fsx-lustre/fsx-lustre.yaml](infrastructure/fsx-lustre/fsx-lustre.yaml) | FSx file system (Retain), FSx security group and its rules |
| monitoring | [infrastructure/monitoring/monitoring.yaml](infrastructure/monitoring/monitoring.yaml) | AWS Budgets alert for the DeploymentId, FSx free-capacity alarm |
| cluster | created by `pcluster create-cluster` from [config/cluster-config.yaml](config/cluster-config.yaml) | head node, Slurm, GPU queue, ParallelCluster IAM roles, log groups |

Design decisions and the documentation each one was checked against are in
[architecture/architecture.md](architecture/architecture.md).

## ParallelCluster and Slurm

* `aws-parallelcluster==3.16.4`, OS `alinux2023`, scheduler `slurm`.
* Head node `t8i.medium` (supports EC2 encryption in transit, unlike t3), IMDSv2 only, encrypted gp3
  root volume, `AmazonSSMManagedInstanceCore` for Session Manager, no SSH key pair.
* One queue `gpu`, one compute resource `gpu-node`, `MinCount 0`, `MaxCount 1`, `ScaledownIdletime`
  10 minutes (staging) or 15 minutes (production).
* Node access to S3 uses ParallelCluster's `S3Access`, limited to this deployment's
  `artifacts/<env>/<id>/*` (read) and `evidence/<env>/<id>/*` (write) prefixes.
* Cluster logs go to CloudWatch Logs with 14-day retention.
* The template is rendered with real IDs and validated twice: offline with the ParallelCluster
  schema (CI and unit tests) and with `pcluster create-cluster --dryrun true` before creation.

## FSx for Lustre

| Setting | Staging | Production |
|---|---|---|
| File system | dedicated | dedicated |
| Deployment type | SCRATCH_2 | SCRATCH_2 (demonstration) |
| Capacity | 1,200 GiB | 1,200 GiB |
| Mount point | `/fsx` | `/fsx` |
| Encryption at rest | always on (FSx service KMS key) | always on |
| Encryption in transit | automatic for clients that support it (g4dn, t8i) | same |
| Network | private subnet of the environment VPC, same AZ as the GPU node | same |

**Independent lifecycle.** The file system is created by its own stack *before* the cluster, with
`DeletionPolicy: Retain`. The cluster mounts it by ID only:

```yaml
SharedStorage:
  - Name: fsx-lustre
    MountDir: /fsx
    StorageType: FsxLustre
    FsxLustreSettings:
      FileSystemId: "fs-..."   # filled in from the fsx stack output
```

With `FileSystemId`, the ParallelCluster schema rejects creation-only settings such as
`StorageCapacity`, and ParallelCluster never deletes the file system. Deleting the cluster therefore
does **not** delete FSx, and FSx keeps billing for its full 1,200 GiB until hpc-terminate deletes it
after ownership verification and approval.

**Ports.** The FSx security group allows only TCP 988 and 1018-1023 (which includes the 1021-1023
named in the ParallelCluster guide), to and from itself and the Lustre client security group. No
CIDR-based rules.

**Not durable.** `SCRATCH_2` data is not replicated and is lost if a server fails. The production
environment here is a **demonstration environment and must not hold irreplaceable business data**.

### Durable storage

For durable data switch the fsx stack to `PERSISTENT_2`:

```yaml
LustreConfiguration:
  DeploymentType: PERSISTENT_2
  PerUnitStorageThroughput: 125        # 125, 250, 500 or 1000 MB/s/TiB
  AutomaticBackupRetentionDays: 7      # backups are billed separately
  CopyTagsToBackups: true
KmsKeyId: <customer-managed key>       # PERSISTENT types accept a CMK
```

`PERSISTENT_2` at 125 MB/s/TiB is $0.145 per GB-month in us-east-1 (2026-12-29 price list) versus
$0.140 for scratch, plus backup storage. Backups are not configured here because SCRATCH_2 does not
support them and they are not in the cost report.

## GPU configuration

* Preferred `g4dn.xlarge` ($0.526/h). If it is not offered, `01-prerequisites.sh` tries
  `g4dn.2xlarge`, `g6.xlarge`, `g5.xlarge` in that order and logs the alternative.
* Quota: "Running On-Demand G and VT instances" (L-DB2E81BA) must be at least 4 vCPUs in us-east-1.
  The prerequisites script checks it and stops with the exact quota code if it is too low.
* ParallelCluster's official AMIs include the NVIDIA driver and CUDA toolkit; Slurm schedules the GPU
  as a GRES. The validation job requests `--gres=gpu:1`.

## Networking and security

* Dedicated VPC per environment, one AZ chosen where both the GPU and head-node types are offered.
* Head node in the public subnet (outbound only in practice: SSH ingress limited to the VPC CIDR).
* GPU node and FSx in the private subnet; one NAT Gateway; free S3 gateway endpoint.
* IAM: separate CodeBuild roles for static checks (no infrastructure permissions), deployment (create
  only; explicit deny on `fsx:DeleteFileSystem` and on deleting environment stacks), validation (SSM
  only on instances tagged `Project=aws-hpc-parallelcluster`) and the teardown trigger (can only start
  `aws-hpc-staging-destroy-pipeline`). ParallelCluster permissions follow the AWS-published
  "pcluster user" and "privileged IAM access mode" policies, limited to the `/parallelcluster/` path.
* Ownership tags on every taggable resource:

```text
Project=aws-hpc-parallelcluster
DeploymentId=<unique-deployment-uuid>
ManagedBy=claude-code-automation
CreatedByScript=true
Environment=staging|production
CreationDate=<UTC-timestamp>
```

* Before creating anything, the conflict check stops if a stack name exists or any resource already
  carries the DeploymentId, and writes `reports/<env>-conflict-report.md`. Nothing is adopted.

## CI/CD

```mermaid
flowchart TB
    DEV["Developer push or pull request"] --> GHA["GitHub Actions CI<br/>lint, tests, scans<br/>no AWS access"]
    DEV --> GH[("GitHub: PawanMude/hpc")]
    OP["Operator starts pipeline manually"] --> CP
    GH -- "CodeConnections" --> CP
    subgraph CTRL["Control plane (never deleted by environment termination)"]
        CP["aws-hpc-deploy-pipeline<br/>CodePipeline V2, 9 stages (19 with staging)"]
        CB1["CodeBuild static<br/>no infra permissions"]
        CB2["CodeBuild infra<br/>create only, cannot delete FSx"]
        CB3["CodeBuild validate<br/>SSM on project instances only"]
        CB4["CodeBuild teardown trigger<br/>start staging destroy only<br/>(unused while staging is off)"]
        REG[("Manifest registry<br/>S3 + KMS HMAC signatures")]
    end
    CP --> CB1
    CP --> CB2
    CP --> CB3
    CP --> CB4
    CB2 --> ENV["Staging or production environment"]
    CB2 --> REG
    CB3 --> REG
    CB4 -- "start + watch" --> TP["aws-hpc-staging-destroy-pipeline<br/>(hpc-terminate repository)"]
    TP --> REG
```

**GitHub Actions** ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs on every push and pull
request with no AWS credentials: bash syntax, ShellCheck, yamllint, cfn-lint, the ParallelCluster
schema check, Markdown/Mermaid lint, unit/ownership/integration tests (moto), the secret scan and
`pip-audit`. Actions are pinned to commit SHAs. There are no containers, so container scanning does
not apply.

**AWS CodePipeline** `aws-hpc-deploy-pipeline` (V2) is defined in
[infrastructure/codepipeline/deploy-pipeline.yaml](infrastructure/codepipeline/deploy-pipeline.yaml),
generated by [scripts/lib/gen_pipeline.py](scripts/lib/gen_pipeline.py). It never starts on push. Its
shape follows `pipeline.staging_enabled` in
[config/deployment-config.yaml](config/deployment-config.yaml).

### Skipping staging

To reduce proof-of-concept cost, `staging_enabled` is currently `false` and the committed pipeline has
9 stages:

| # | Stage | What runs |
|---|---|---|
| 1 | Source | GitHub via CodeConnections |
| 2 | StaticValidation | `tests/run-static-checks.sh` |
| 3 | SecurityChecks | secret scan, IAM/SG/encryption tests |
| 4 | InfrastructureTests | unit, ownership, integration tests; `validate-template` |
| 5 | ProductionReadiness | records the commit and that staging was skipped |
| 6 | ProductionDeploymentApproval | manual approval by a person in CodePipeline |
| 7 | ProductionDeployment | approval check, budget gate, 01-04, first signed manifest |
| 8 | ProductionValidation | 05-08 |
| 9 | FinalDeploymentEvidence | 09, 10 |

**Production always waits for a person.** Stage 6 is a CodePipeline manual approval, and nothing
production-related is created until someone approves it in the console. Stage 7 then checks, before it
creates anything, that `ProductionDeploymentApproval` was approved in this same pipeline run
(`hpcdeploy.pipeline verify-production-approval`). It stops if the approval was rejected, is still
waiting, came from another run, or if the build was started outside the pipeline. The approver and
comment are saved in `reports/production-approval.json`. The deploy role can read only this
pipeline's action history for that check. The same approval stage and check apply with staging on.

What this gives up: nothing is tried on a throwaway environment first, so any first-run problem
(GPU quota, an instance type that is not offered in the chosen Availability Zone, a bootstrap
failure) shows up in production. Every other safeguard stays: the manual production approval, the
budget gate, the signed manifest, and termination only through hpc-terminate with its own dry run,
approval and typed confirmation.

### Full flow with staging

Set `staging_enabled: true`, run `python scripts/lib/gen_pipeline.py`, commit the regenerated
template and redeploy the pipeline stack to get the 19-stage flow:

| # | Stage | What runs |
|---|---|---|
| 1 | Source | GitHub via CodeConnections |
| 2 | StaticValidation | `tests/run-static-checks.sh` |
| 3 | SecurityChecks | secret scan, IAM/SG/encryption tests |
| 4 | InfrastructureTests | unit, ownership, integration tests; `validate-template` |
| 5 | StagingDeployment | budget gate, 01-04, first signed manifest |
| 6 | ClusterValidation | 05 |
| 7 | SlurmWorkload | 07 |
| 8 | FsxValidation | 06 |
| 9 | GpuValidation | 08 |
| 10 | EvidenceCollection | 09 |
| 11 | CostReport | 10 |
| 12 | StagingTeardownReadiness | readiness report |
| 13 | StagingTerminationApproval | manual approval |
| 14 | StagingTermination | starts hpc-terminate's staging destroy pipeline and watches it |
| 15 | ProductionReadiness | verifies the signed staging teardown report and the same commit |
| 16 | ProductionDeploymentApproval | manual approval |
| 17 | ProductionDeployment | same as stage 5 for production |
| 18 | ProductionValidation | 05-08 |
| 19 | FinalDeploymentEvidence | 09, 10 |

Production is never terminated by this pipeline.

## Deployment lifecycle

```mermaid
flowchart TD
    A["1 Source"] --> B["2-4 Static validation, security checks, infrastructure tests"]
    B --> S{"pipeline.staging_enabled?"}
    S -- "false (current PoC setting)" --> P["Production readiness: same commit, staging skipped"]
    S -- "true" --> C{"Budget gate: estimate within limit?"}
    C -- "no, and not approved" --> X["Stop: nothing created"]
    C -- "yes" --> D["5 Staging: network, FSx, monitoring, ParallelCluster"]
    D --> E["6-9 Validate cluster, Slurm job, FSx, GPU"]
    E --> F["10-12 Evidence, signed manifest, cost report, teardown readiness"]
    F --> G{"13 Approve staging termination"}
    G --> H["14 hpc-terminate staging destroy: dry run, own approval, typed confirmation"]
    H --> I{"15 Staging fully terminated and same commit?"}
    I -- "no" --> Y["Stop: production blocked"]
    I -- "yes" --> P
    P --> J{"Manual production approval"}
    J --> G2{"Budget gate: production estimate within limit?"}
    G2 -- "no, and not approved" --> X
    G2 -- "yes" --> K["Production deployment from the same source revision"]
    K --> L["Production validation and final evidence"]
    L --> M["Production keeps running until a separate production destroy approval"]
```

## Deploying

Nothing in this section has been run yet. Each step creates billable resources.

### One-time prerequisites

1. **AWS access** for an administrator in the target account (IAM Identity Center or a role; no
   long-lived keys in Git).
2. **GPU quota**: L-DB2E81BA at least 4 vCPUs in us-east-1.
3. **Cost allocation tag**: activate `DeploymentId` as a user-defined cost allocation tag so the
   per-deployment AWS Budgets alert can match.
4. **Control plane** (once, about $3.91 per month with staging off):

   ```bash
   ADMIN_ROLE_ARN=arn:aws:iam::<account>:role/<admin-role> scripts/00-bootstrap-control-plane.sh
   ```

5. **GitHub connection**: complete the `aws-hpc-github` connection in the console
   (Developer Tools > Settings > Connections) and allow both repositories.
6. Bootstrap the termination pipelines from hpc-terminate (its README). With staging off, only the
   production destroy pipeline is used.

### Run the pipeline

```bash
aws codepipeline start-pipeline-execution --name aws-hpc-deploy-pipeline --region us-east-1
# Only if a human approved running above the budget limit:
aws codepipeline start-pipeline-execution --name aws-hpc-deploy-pipeline --region us-east-1 \
  --variables name=BUDGET_APPROVED,value=true
```

### Run the scripts by hand (same steps the pipeline runs)

The commands below use `staging`. With staging switched off, run the same commands with `production`.

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-pipeline.txt
export REGISTRY_BUCKET=aws-hpc-pc-registry-<account>-us-east-1
export MANIFEST_SIGNING_KEY_ARN=<ManifestSigningKeyArn output>
scripts/01-prerequisites.sh staging
scripts/10-generate-cost-report.sh staging --gate
scripts/02-create-network.sh staging
scripts/03-create-fsx.sh staging
scripts/04-deploy-cluster.sh staging
scripts/05-validate-cluster.sh staging
scripts/06-validate-fsx.sh staging
scripts/07-submit-sample-job.sh staging
scripts/08-validate-gpu.sh staging
scripts/09-collect-evidence.sh staging
```

Every script uses `set -euo pipefail`, structured logs, retries with backoff, explicit timeouts, and
is safe to re-run: existing stacks are reused only when their `DeploymentId` tag matches.

## Workloads

| File | What it proves |
|---|---|
| [workloads/hello-hpc.sh](workloads/hello-hpc.sh) | Slurm job reads `/fsx/.../input/sample.txt`, writes word counts and a JSON status (job ID, node, elapsed ms, output path) to `/fsx` |
| [workloads/fsx-io-validation.sh](workloads/fsx-io-validation.sh) | On the GPU node: `mount`, `df -h`, `lfs df -h`, `lfs getstripe`; reads a token the head node wrote, writes one back, checks ownership; 4 parallel 256 MiB writers into a fully striped directory with checksum verification (about 1 GiB, deleted afterwards) |
| [workloads/gpu-validation.sh](workloads/gpu-validation.sh) | `--gres=gpu:1` allocation, `CUDA_VISIBLE_DEVICES`, `nvidia-smi`, CUDA toolkit |
| [workloads/gpu-sample-job.py](workloads/gpu-sample-job.py) | Matrix multiply on the GPU (PyTorch, CuPy, or a CUDA C kernel built with `nvcc`), checked against a CPU reference |

The scripts in [scripts/remote/](scripts/remote/) run on the head node through SSM Run Command,
submit the jobs as `ec2-user` with `sbatch --wait`, and capture `sinfo`, `squeue`, `scontrol` and
`sacct` output. SSM output also lands in the registry under `evidence/<env>/<id>/ssm/`.

## Testing and evidence

```bash
bash tests/run-static-checks.sh
python -m pytest -q tests
```

* `tests/unit`: config validation, naming and UUIDs, cluster-config rendering against the
  ParallelCluster schema, manifest signing and tamper detection, cost model and budget gate, the
  both pipeline shapes (9 stages without staging, 19 with it).
* `tests/ownership`: ownership tags on every taggable resource, FSx `Retain` and independent lifecycle,
  the deploy role's deny on FSx deletion, no destruction code in this repository.
* `tests/security`: IAM (no `*` actions, IAM writes only under `/parallelcluster/`), no internet
  ingress, FSx ports only 988 and 1018-1023, encrypted/versioned/TLS-only registry, IMDSv2,
  encrypted root volumes, Actions pinned to SHAs, secret scan.
* `tests/integration`: moto-backed registry round trip with KMS HMAC, tamper detection with S3
  versioning, conflict detection, and the real network template created in moto's CloudFormation.

Deployment evidence (command output, job logs, inventory) is written to `evidence/<env>/` locally
(ignored by Git) and to `s3://<registry>/evidence/<env>/<deployment-id>/`.

## Cost estimates

Generated from AWS Price List data for us-east-1 retrieved on 2026-12-29 (on-demand, USD).
`scripts/10-generate-cost-report.sh` refreshes the rates from the AWS Price List Query API before a
real deployment and falls back to the dated snapshot in [pricing/](pricing/) only when offline,
saying so in the report.

| Per environment | Hourly | Daily | Monthly |
|---|---:|---:|---:|
| Cluster running, GPU busy | $0.8779 | $21.07 | $640.85 |
| GPU scaled to zero | $0.3475 | $8.34 | $253.67 |
| Cluster deleted, FSx left behind | $0.2303 | $5.53 | $168.10 |

| Runtime | 1 h | 2 h | 4 h | 8 h | 24 h | 7 days | 30 days |
|---|---:|---:|---:|---:|---:|---:|---:|
| One environment, GPU busy | $0.88 | $1.76 | $3.51 | $7.02 | $21.07 | $147.48 | $632.07 |
| Both environments together | $1.76 | $3.51 | $7.02 | $14.05 | $42.14 | $294.97 | $1,264.14 |

The largest items are the GPU instance ($0.526/h) and FSx storage (1,200 GiB x $0.140 per GB-month
= $168 per month, billed whether or not it is used). The control plane costs about $3.91 per month
with staging off ($4.75 with it on).

**Typical demonstration** (production for 24 hours with the GPU busy for 2 of them, plus one month
of control plane): **$13.31 with staging off**, against $17.66 with a 4-hour staging run first. The
biggest saving is still terminating production soon after the demonstration: left running idle, it
costs about $254 per month, mostly FSx storage.
Full reports, including per-resource tables, scale-to-zero and FSx-left-behind scenarios, savings
from complete termination, assumptions and risks:

* [docs/cost-estimates/staging-cost-estimate.md](docs/cost-estimates/staging-cost-estimate.md)
* [docs/cost-estimates/production-cost-estimate.md](docs/cost-estimates/production-cost-estimate.md)
* [docs/cost-estimates/combined-cost-estimate.md](docs/cost-estimates/combined-cost-estimate.md)

`actual-resource-inventory.md` is generated from the live manifest after deployment, and
`teardown-cost-verification.md` by hpc-terminate after termination.

**Budget gate.** The deploy stage stops when the estimate for the planned runtime exceeds the limit
in `config/<env>-config.yaml` (staging: 8 h, $25; production: 24 h, $40), unless the pipeline was
started with `BUDGET_APPROVED=true`.

## Deployment manifests

After each environment deployment a manifest is written to the protected registry:
`s3://aws-hpc-pc-registry-<account>-us-east-1/manifests/<env>/<deployment-id>/manifest.json`, plus
`manifest.json.sha256`, `manifest.json.sig.json` and `manifests/<env>/current.json`.

It records the account, region, environment, deployment UUID, repository and commit SHA, every stack
ID, the cluster name and stack, FSx ID, ARN, security group, subnet and VPC, EC2 instance and EBS volume
IDs, network IDs, tags, creation timestamps, phase dependencies, ownership status, deletion eligibility
and the estimated hourly and monthly cost.

The registry bucket is KMS-encrypted, versioned, private, TLS-only, and denies deleting manifests,
evidence and reports to everyone except the named administrator. The SHA-256 detects modification;
the KMS HMAC (which only the deploy role can generate) detects forgery. The contract shared with
hpc-terminate is [contracts/manifest-v1.md](contracts/manifest-v1.md). Manifests are never committed
to Git.

## Repository layout

```text
hpc/
├── architecture/        Mermaid sources and architecture decisions
├── config/              deployment, staging, production and cluster configuration
├── contracts/           manifest contract shared with hpc-terminate
├── docs/cost-estimates/ cost reports generated from the 2026-12-29 price list
├── hpcdeploy/           Python: config, rendering, manifests, cost model, pipeline steps
├── infrastructure/      CloudFormation: network, fsx-lustre, monitoring, iam, control-plane,
│                        codebuild, codepipeline; parallelcluster notes
├── pricing/             dated Price List snapshot (offline fallback only)
├── scripts/             00-10 deployment scripts, remote SSM scripts, pipeline dispatcher
├── workloads/           Slurm, FSx and GPU workloads
├── tests/               unit, integration, security, ownership
├── reports/ evidence/ state/   generated at run time, ignored by Git
└── .github/workflows/ci.yml
```

## License

[MIT](LICENSE)
