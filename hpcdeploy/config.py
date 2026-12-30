"""Load and validate deployment configuration (no AWS calls)."""
from __future__ import annotations

import ipaddress
import pathlib
from typing import Any, Dict

import yaml

from .common import ENVIRONMENTS, PROJECT, REGION, ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"

FSX_SCRATCH2_ALLOWED = [1200, 2400] + [2400 * n for n in range(2, 41)]


def _load_yaml(path: pathlib.Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValidationError(f"{path} must contain a mapping")
    return data


def load(env: str, config_dir: pathlib.Path = CONFIG_DIR) -> Dict[str, Any]:
    """Return the merged global + environment configuration, validated."""
    if env not in ENVIRONMENTS:
        raise ValidationError(f"unknown environment {env!r}")
    base = _load_yaml(config_dir / "deployment-config.yaml")
    env_cfg = _load_yaml(config_dir / f"{env}-config.yaml")
    cfg = dict(base)
    cfg["env"] = env_cfg
    validate(cfg, env)
    return cfg


def validate(cfg: Dict[str, Any], env: str) -> None:
    errors = []
    if cfg.get("project") != PROJECT:
        errors.append(f"project must be {PROJECT}")
    if cfg.get("region") != REGION:
        errors.append(f"region must be {REGION} (never changed silently)")
    fsx = cfg.get("fsx", {})
    if fsx.get("deployment_type") != "SCRATCH_2":
        errors.append("fsx.deployment_type must be SCRATCH_2 for this proof of concept")
    if fsx.get("storage_capacity_gib") not in FSX_SCRATCH2_ALLOWED:
        errors.append("fsx.storage_capacity_gib must be 1200, 2400 or a multiple of 2400 (SCRATCH_2 SSD)")
    if fsx.get("mount_dir") != "/fsx":
        errors.append("fsx.mount_dir must be /fsx")
    gpu = cfg.get("gpu", {})
    if not str(gpu.get("preferred_instance_type", "")).startswith(("g4dn.", "g5.", "g6.")):
        errors.append("gpu.preferred_instance_type must be an NVIDIA G-family instance type")
    if gpu.get("max_count") != 1:
        errors.append("gpu.max_count must be 1 (one GPU node)")
    if not isinstance(cfg.get("pipeline", {}).get("staging_enabled"), bool):
        errors.append("pipeline.staging_enabled must be true or false")
    e = cfg.get("env", {})
    if e.get("environment") != env:
        errors.append(f"{env}-config.yaml must declare environment: {env}")
    try:
        vpc = ipaddress.ip_network(e.get("vpc_cidr", ""))
        for key in ("public_subnet_cidr", "private_subnet_cidr"):
            sub = ipaddress.ip_network(e.get(key, ""))
            if not sub.subnet_of(vpc):
                errors.append(f"{key} {sub} is not inside vpc_cidr {vpc}")
        pub = ipaddress.ip_network(e["public_subnet_cidr"])
        prv = ipaddress.ip_network(e["private_subnet_cidr"])
        if pub.overlaps(prv):
            errors.append("public and private subnets overlap")
    except (ValueError, KeyError) as exc:
        errors.append(f"invalid CIDR configuration: {exc}")
    if e.get("gpu_min_count") not in (0, 1):
        errors.append("gpu_min_count must be 0 (scale to zero) or 1")
    budget = e.get("budget", {})
    for key in ("planned_runtime_hours", "max_estimated_usd", "monthly_budget_usd"):
        if not isinstance(budget.get(key), (int, float)) or budget.get(key) <= 0:
            errors.append(f"budget.{key} must be a positive number")
    if errors:
        raise ValidationError("; ".join(errors))


def other_env_cidrs_do_not_overlap(config_dir: pathlib.Path = CONFIG_DIR) -> bool:
    a = ipaddress.ip_network(_load_yaml(config_dir / "staging-config.yaml")["vpc_cidr"])
    b = ipaddress.ip_network(_load_yaml(config_dir / "production-config.yaml")["vpc_cidr"])
    return not a.overlaps(b)


def staging_enabled(config_dir: pathlib.Path = CONFIG_DIR) -> bool:
    """Whether the pipeline deploys and terminates staging before production."""
    return bool(_load_yaml(config_dir / "deployment-config.yaml").get("pipeline", {}).get("staging_enabled", True))
