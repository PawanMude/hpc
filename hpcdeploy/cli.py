"""Command-line entry point used by scripts/*.sh and the pipeline.

    python -m hpcdeploy <command> [options]

Commands that only read AWS: conflict-check, inventory, collect-manifest (read part),
cost-report --live. Commands that write: seal-manifest (S3 + KMS GenerateMac, control plane only).
Infrastructure itself is created by the bash scripts through CloudFormation and pcluster.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any, Dict

from . import config as config_mod
from . import cost, manifest, render
from .common import (REGION, ValidationError, get_logger, name_prefix, new_deployment_id,
                     ownership_tags, stack_names, utc_now, validate_deployment_id)

ROOT = pathlib.Path(__file__).resolve().parents[1]
log = get_logger("hpcdeploy.cli")


def state_dir(env: str) -> pathlib.Path:
    d = ROOT / "state" / env
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_json(path: pathlib.Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ commands
def cmd_new_deployment(args) -> int:
    path = state_dir(args.env) / "deployment.json"
    if path.exists():
        existing = read_json(path)
        validate_deployment_id(existing["deployment_id"])
        log.info("reusing deployment id %s for %s (idempotent re-run)", existing["deployment_id"], args.env)
        print(existing["deployment_id"])
        return 0
    dep = new_deployment_id()
    created = utc_now()
    data = {
        "environment": args.env,
        "deployment_id": dep,
        "creation_date": created,
        "name_prefix": name_prefix(args.env, dep),
        "stacks": stack_names(args.env, dep),
        "tags": ownership_tags(args.env, dep, created),
    }
    write_json(path, data)
    log.info("generated deployment id %s for %s", dep, args.env)
    print(dep)
    return 0


def cmd_show(args) -> int:
    data = read_json(state_dir(args.env) / "deployment.json")
    value: Any = data
    for part in args.field.split("."):
        value = value[part]
    print(value if not isinstance(value, (dict, list)) else json.dumps(value))
    return 0


def cmd_conflict_check(args) -> int:
    """Stop if any resource this deployment would create already exists."""
    from . import aws  # pylint: disable=import-outside-toplevel
    dep = read_json(state_dir(args.env) / "deployment.json")
    cfn = aws.client("cloudformation")
    conflicts = []
    for key, name in dep["stacks"].items():
        if aws.stack_exists(cfn, name):
            conflicts.append(f"CloudFormation stack {name} ({key}) already exists")
    tagging = aws.client("resourcegroupstaggingapi")
    pages = tagging.get_paginator("get_resources").paginate(
        TagFilters=[{"Key": "DeploymentId", "Values": [dep["deployment_id"]]}])
    for page in pages:
        for res in page["ResourceTagMappingList"]:
            conflicts.append(f"resource already tagged with this DeploymentId: {res['ResourceARN']}")
    report = ROOT / "reports" / f"{args.env}-conflict-report.md"
    report.parent.mkdir(exist_ok=True)
    if conflicts:
        report.write_text("# Conflict report\n\nDeployment stopped. Nothing was created, modified or adopted.\n\n"
                          + "\n".join(f"- {c}" for c in conflicts) + "\n", encoding="utf-8")
        log.error("conflicts found; see %s", report)
        return 3
    report.write_text(f"# Conflict report\n\nNo conflicts for {dep['deployment_id']} ({utc_now()}).\n", encoding="utf-8")
    return 0


def cmd_render_cluster_config(args) -> int:
    cfg = config_mod.load(args.env)
    dep = read_json(state_dir(args.env) / "deployment.json")
    outputs = {}
    outputs.update(read_json(pathlib.Path(args.network_outputs)))
    outputs.update(read_json(pathlib.Path(args.fsx_outputs)))
    choice = read_json(state_dir(args.env) / "instance-choice.json") if (state_dir(args.env) / "instance-choice.json").exists() else {}
    values = render.build_values(cfg, args.env, dep["deployment_id"], dep["creation_date"], outputs,
                                 args.registry_bucket, choice.get("head_node_instance_type"),
                                 choice.get("gpu_instance_type"))
    text = render.render(values)
    render.validate_rendered(text, dep["stacks"]["cluster"])
    out = state_dir(args.env) / "cluster-config.rendered.yaml"
    out.write_text(text, encoding="utf-8")
    log.info("rendered and schema-validated %s", out)
    print(out)
    return 0


def _estimates(live: bool):
    cfgs = {e: config_mod.load(e) for e in ("staging", "production")}
    types = sorted({c["head_node"]["instance_type"] for c in cfgs.values()}
                   | {c["gpu"]["preferred_instance_type"] for c in cfgs.values()})
    pricing = None
    if live:
        from . import aws  # pylint: disable=import-outside-toplevel
        pricing = aws.client("pricing")
    rates = cost.get_rates(types, pricing_client=pricing)
    ests = {}
    for env, cfg in cfgs.items():
        choice_path = ROOT / "state" / env / "instance-choice.json"
        choice = read_json(choice_path) if choice_path.exists() else {}
        head, gpu = choice.get("head_node_instance_type"), choice.get("gpu_instance_type")
        if head or gpu:
            rates = cost.get_rates(sorted(set(types) | {t for t in (head, gpu) if t}), pricing_client=pricing)
        ests[env] = cost.estimate_environment(cfg, rates, head, gpu)
    return cfgs, rates, ests


def cmd_cost_report(args) -> int:
    cfgs, rates, ests = _estimates(args.live)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    for env in ("staging", "production"):
        (out / f"{env}-cost-estimate.md").write_text(cost.environment_report(ests[env], cfgs[env]), encoding="utf-8")
        write_json(out / f"{env}-cost-estimate.json", ests[env])
    with_staging = config_mod.staging_enabled()
    control = cost.control_plane_monthly(rates, staging_enabled=with_staging)
    other = cost.control_plane_monthly(rates, staging_enabled=not with_staging)
    (out / "combined-cost-estimate.md").write_text(
        cost.combined_report(ests["staging"], ests["production"], control, staging_enabled=with_staging,
                             control_other_mode=other), encoding="utf-8")
    log.info("wrote cost reports to %s (source: %s)", out, rates["source"])
    return 0


def cmd_budget_gate(args) -> int:
    cfgs, _rates, ests = _estimates(args.live)
    ok, message = cost.budget_gate(ests[args.env], cfgs[args.env], args.approved)
    print(message)
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / f"{args.env}-budget-gate.txt").write_text(message + "\n", encoding="utf-8")
    return 0 if ok else 4


def cmd_collect_manifest(args) -> int:
    """Read-only discovery of everything this deployment created, then build the manifest."""
    from . import aws  # pylint: disable=import-outside-toplevel
    cfg = config_mod.load(args.env)
    dep = read_json(state_dir(args.env) / "deployment.json")
    cfn = aws.client("cloudformation")
    ec2 = aws.client("ec2")
    stacks = {}
    for key in ("network", "fsx", "monitoring"):
        desc = aws.describe_stack(cfn, dep["stacks"][key])
        if desc["tags"].get("DeploymentId") != dep["deployment_id"]:
            raise ValidationError(f"stack {desc['stack_name']} is not tagged with this deployment id")
        stacks[key] = desc
    cluster: Dict[str, Any] = {}
    instances, volumes = [], []
    if aws.stack_exists(cfn, dep["stacks"]["cluster"]):
        cdesc = aws.describe_stack(cfn, dep["stacks"]["cluster"])
        cluster = {"name": dep["stacks"]["cluster"], "stack_id": cdesc["stack_id"], "status": cdesc["status"],
                   "created_at": cdesc["created_at"], "parallelcluster_version": cfg["parallelcluster_version"],
                   "scheduler": "slurm", "queues": ["gpu"], "compute_resources": ["gpu-node"]}
        resp = ec2.describe_instances(Filters=[
            {"Name": "tag:parallelcluster:cluster-name", "Values": [cluster["name"]]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}])
        for r in resp["Reservations"]:
            for i in r["Instances"]:
                tags = {t["Key"]: t["Value"] for t in i.get("Tags", [])}
                if tags.get("DeploymentId") != dep["deployment_id"]:
                    raise ValidationError(f"instance {i['InstanceId']} lacks this deployment's DeploymentId tag")
                instances.append({"InstanceId": i["InstanceId"], "NodeType": tags.get("parallelcluster:node-type", "Node"),
                                  "InstanceType": i["InstanceType"], "LaunchTime": i["LaunchTime"].strftime("%Y-%m-%dT%H:%M:%SZ")})
                for bdm in i.get("BlockDeviceMappings", []):
                    if "Ebs" in bdm:
                        volumes.append({"VolumeId": bdm["Ebs"]["VolumeId"], "Attachment": f"{i['InstanceId']}:{bdm['DeviceName']}"})
        cluster["head_node_instance_id"] = next((i["InstanceId"] for i in instances if i["NodeType"] == "HeadNode"), None)
        cluster["compute_instance_ids"] = [i["InstanceId"] for i in instances if i["NodeType"] != "HeadNode"]
    est_path = ROOT / "reports" / f"{args.env}-cost-estimate.json"
    est = read_json(est_path) if est_path.exists() else {"hourly_usd": 0.0, "monthly_usd": 0.0}
    m = manifest.build_manifest(
        env=args.env, deployment_id=dep["deployment_id"], account_id=aws.account_id(), region=REGION,
        repository=args.repository, commit_sha=args.commit_sha, creation_date=dep["creation_date"],
        tags=dep["tags"], stacks=stacks, cluster=cluster, instances=instances, volumes=volumes,
        cost_estimate=manifest.estimate_summary(est) if "pricing_source" in est else est,
        protected_resources=[
            {"type": "AWS::S3::Bucket", "id": args.registry_bucket, "reason": "manifest registry (control plane)",
             "deletion_eligible": False},
            {"type": "AWS::CodePipeline::Pipeline", "id": "aws-hpc-deploy-pipeline", "reason": "control plane",
             "deletion_eligible": False},
        ])
    write_json(state_dir(args.env) / "manifest.json", m)
    log.info("manifest built with %d resources", len(m["resources"]))
    return 0


def cmd_seal_manifest(args) -> int:
    from . import aws  # pylint: disable=import-outside-toplevel
    m = read_json(state_dir(args.env) / "manifest.json")
    signer = manifest.KmsSigner(aws.client("kms"), args.signing_key_arn)
    sealed = manifest.seal(m, signer)
    keys = manifest.store(aws.client("s3"), args.registry_bucket, m, sealed)
    (state_dir(args.env) / "manifest.json.sha256").write_text(sealed["sha256"] + "\n", encoding="utf-8")
    write_json(state_dir(args.env) / "manifest-location.json", {"bucket": args.registry_bucket, **keys, "sha256": sealed["sha256"]})
    print(json.dumps(keys))
    return 0


def cmd_inventory(args) -> int:
    from . import inventory  # pylint: disable=import-outside-toplevel
    m = read_json(state_dir(args.env) / "manifest.json")
    text = inventory.build_report(m)
    out = ROOT / "reports" / f"{args.env}-actual-resource-inventory.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(out)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="hpcdeploy")
    sub = p.add_subparsers(dest="cmd", required=True)

    def env_arg(sp):
        sp.add_argument("--env", required=True, choices=["staging", "production"])

    sp = sub.add_parser("new-deployment"); env_arg(sp); sp.set_defaults(fn=cmd_new_deployment)
    sp = sub.add_parser("show"); env_arg(sp); sp.add_argument("field"); sp.set_defaults(fn=cmd_show)
    sp = sub.add_parser("conflict-check"); env_arg(sp); sp.set_defaults(fn=cmd_conflict_check)
    sp = sub.add_parser("render-cluster-config"); env_arg(sp)
    sp.add_argument("--network-outputs", required=True); sp.add_argument("--fsx-outputs", required=True)
    sp.add_argument("--registry-bucket", required=True); sp.set_defaults(fn=cmd_render_cluster_config)
    sp = sub.add_parser("cost-report"); sp.add_argument("--live", action="store_true"); sp.set_defaults(fn=cmd_cost_report)
    sp = sub.add_parser("budget-gate"); env_arg(sp); sp.add_argument("--live", action="store_true")
    sp.add_argument("--approved", action="store_true"); sp.set_defaults(fn=cmd_budget_gate)
    sp = sub.add_parser("collect-manifest"); env_arg(sp)
    sp.add_argument("--repository", required=True); sp.add_argument("--commit-sha", required=True)
    sp.add_argument("--registry-bucket", required=True); sp.set_defaults(fn=cmd_collect_manifest)
    sp = sub.add_parser("seal-manifest"); env_arg(sp)
    sp.add_argument("--registry-bucket", required=True); sp.add_argument("--signing-key-arn", required=True)
    sp.set_defaults(fn=cmd_seal_manifest)
    sp = sub.add_parser("inventory"); env_arg(sp); sp.set_defaults(fn=cmd_inventory)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except ValidationError as exc:
        log.error("validation failed: %s", exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
