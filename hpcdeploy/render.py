"""Render config/cluster-config.yaml with real stack outputs and validate it.

Validation uses the ParallelCluster package's own configuration schema offline
(no AWS calls). `pcluster create-cluster --dryrun true` then performs the
AWS-side validators (subnets, security-group ports to FSx, quotas) at deploy time.
"""
from __future__ import annotations

import os
import pathlib
import re
from typing import Any, Dict

import yaml

from .common import (FSX_MOUNT_DIR, MANAGED_BY, PROJECT, REGION, ValidationError,
                     validate_deployment_id, validate_environment)

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "config" / "cluster-config.yaml"
PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)\}")

ID_PATTERNS = {
    "PUBLIC_SUBNET_ID": r"^subnet-[0-9a-f]{8,17}$",
    "PRIVATE_SUBNET_ID": r"^subnet-[0-9a-f]{8,17}$",
    "LUSTRE_CLIENT_SG_ID": r"^sg-[0-9a-f]{8,17}$",
    "FSX_FILE_SYSTEM_ID": r"^fs-[0-9a-f]{8,21}$",
    "VPC_CIDR": r"^10\.\d{1,3}\.0\.0/16$",
}


def build_values(cfg: Dict[str, Any], env: str, deployment_id: str, creation_date: str,
                 outputs: Dict[str, str], registry_bucket: str,
                 head_node_instance_type: str | None = None,
                 gpu_instance_type: str | None = None) -> Dict[str, str]:
    """Collect every placeholder value from config + CloudFormation outputs."""
    validate_environment(env)
    validate_deployment_id(deployment_id)
    e = cfg["env"]
    nat = bool(e.get("enable_nat_gateway", True))
    values = {
        "REGION": REGION,
        "OS": cfg.get("os", "alinux2023"),
        "HEAD_NODE_INSTANCE_TYPE": head_node_instance_type or cfg["head_node"]["instance_type"],
        "PUBLIC_SUBNET_ID": outputs["PublicSubnetId"],
        # Without a NAT Gateway the private subnet has no route to AWS APIs, so the GPU
        # queue must use the public subnet (documented cost-saving alternative).
        "PRIVATE_SUBNET_ID": outputs["PrivateSubnetId"] if nat else outputs["PublicSubnetId"],
        "LUSTRE_CLIENT_SG_ID": outputs["LustreClientSecurityGroupId"],
        "VPC_CIDR": outputs.get("VpcCidr", e["vpc_cidr"]),
        "REGISTRY_BUCKET": registry_bucket,
        "ENVIRONMENT": env,
        "DEPLOYMENT_ID": deployment_id,
        "SCALEDOWN_IDLETIME": str(int(e.get("scaledown_idletime_minutes", 10))),
        "GPU_INSTANCE_TYPE": gpu_instance_type or cfg["gpu"]["preferred_instance_type"],
        "GPU_MIN_COUNT": str(int(e.get("gpu_min_count", 0))),
        "GPU_MAX_COUNT": str(int(cfg["gpu"].get("max_count", 1))),
        "FSX_MOUNT_DIR": cfg["fsx"].get("mount_dir", FSX_MOUNT_DIR),
        "FSX_FILE_SYSTEM_ID": outputs["FileSystemId"],
        "PROJECT": PROJECT,
        "MANAGED_BY": MANAGED_BY,
        "CREATION_DATE": creation_date,
    }
    for key, pattern in ID_PATTERNS.items():
        if not re.match(pattern, values[key]):
            raise ValidationError(f"{key}={values[key]!r} does not look like a valid value")
    return values


def render(values: Dict[str, str], template_path: pathlib.Path = TEMPLATE) -> str:
    text = template_path.read_text(encoding="utf-8")
    missing = sorted({m for m in PLACEHOLDER.findall(text) if m not in values})
    if missing:
        raise ValidationError(f"cluster config placeholders without values: {missing}")
    rendered = PLACEHOLDER.sub(lambda m: values[m.group(1)], text)
    if PLACEHOLDER.search(rendered):
        raise ValidationError("rendered cluster config still contains placeholders")
    return rendered


def validate_rendered(rendered: str, cluster_name: str) -> Dict[str, Any]:
    """Schema-validate with ParallelCluster's own schema, then apply project rules."""
    data = yaml.safe_load(rendered)
    storage = data.get("SharedStorage", [])
    fsx = [s for s in storage if s.get("StorageType") == "FsxLustre"]
    if len(fsx) != 1:
        raise ValidationError("exactly one FsxLustre shared storage entry is required")
    settings = fsx[0].get("FsxLustreSettings", {})
    if set(settings) != {"FileSystemId"}:
        raise ValidationError(
            "FsxLustreSettings must contain only FileSystemId when using an existing file system "
            f"(found {sorted(settings)})")
    if fsx[0].get("MountDir") != FSX_MOUNT_DIR:
        raise ValidationError("FSx must be mounted at /fsx")
    if data.get("Region") != REGION:
        raise ValidationError("cluster Region must be us-east-1")
    queues = data["Scheduling"]["SlurmQueues"]
    gpu_resources = [cr for q in queues for cr in q["ComputeResources"]]
    if len(gpu_resources) != 1 or gpu_resources[0].get("MaxCount") != 1:
        raise ValidationError("exactly one compute resource with MaxCount 1 (one GPU node) is required")

    # Offline schema load. ParallelCluster resolves a region while building defaults;
    # provide one plus inert credentials so no real AWS identity is ever used here.
    env_backup = {k: os.environ.get(k) for k in ("AWS_DEFAULT_REGION", "AWS_ACCESS_KEY_ID",
                                                  "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")}
    try:
        os.environ["AWS_DEFAULT_REGION"] = REGION
        os.environ["AWS_ACCESS_KEY_ID"] = "offline-schema-validation"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "offline-schema-validation"
        os.environ.pop("AWS_SESSION_TOKEN", None)
        from pcluster.schemas.cluster_schema import ClusterSchema  # pylint: disable=import-outside-toplevel
        ClusterSchema(cluster_name=cluster_name).load(data)
    except ImportError as exc:  # pragma: no cover - CI installs aws-parallelcluster
        raise ValidationError("aws-parallelcluster is not installed; cannot validate schema") from exc
    except Exception as exc:  # marshmallow ValidationError and friends
        raise ValidationError(f"ParallelCluster schema validation failed: {exc}") from exc
    finally:
        for k, v in env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return data
