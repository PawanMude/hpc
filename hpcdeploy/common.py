"""Shared constants and helpers for the creation repository.

Nothing in this module calls AWS.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
import re
import sys
import uuid
from typing import Any, Dict, List

PROJECT = "aws-hpc-parallelcluster"
MANAGED_BY = "claude-code-automation"
REGION = "us-east-1"
ENVIRONMENTS = ("staging", "production")
ENV_SHORT = {"staging": "stg", "production": "prd"}
FSX_MOUNT_DIR = "/fsx"

UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
NAME_PREFIX_RE = re.compile(r"^hpc-(stg|prd)-[0-9a-f]{8}$")
ACCOUNT_RE = re.compile(r"^\d{12}$")
UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class ValidationError(ValueError):
    """Raised when an input fails validation before any AWS call is made."""


def get_logger(name: str = "hpcdeploy") -> logging.Logger:
    """Structured (key=value) logger writing to stderr."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("ts=%(asctime)s level=%(levelname)s component=%(name)s msg=\"%(message)s\"",
                              "%Y-%m-%dT%H:%M:%SZ")
        )
        logging.Formatter.converter = __import__("time").gmtime
        logger.addHandler(handler)
        logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
    return logger


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_deployment_id() -> str:
    """Independently generated UUIDv4 for one environment deployment."""
    return str(uuid.uuid4())


def validate_environment(env: str) -> str:
    if env not in ENVIRONMENTS:
        raise ValidationError(f"environment must be one of {ENVIRONMENTS}, got {env!r}")
    return env


def validate_deployment_id(deployment_id: str) -> str:
    if not isinstance(deployment_id, str) or not UUID4_RE.match(deployment_id):
        raise ValidationError(f"deployment id is not a lowercase UUIDv4: {deployment_id!r}")
    return deployment_id


def validate_region(region: str) -> str:
    if region != REGION:
        raise ValidationError(f"region must be {REGION}; refusing {region!r} (never changed silently)")
    return region


def name_prefix(env: str, deployment_id: str) -> str:
    """Unique, collision-resistant resource name prefix, e.g. hpc-stg-1a2b3c4d."""
    validate_environment(env)
    validate_deployment_id(deployment_id)
    return f"hpc-{ENV_SHORT[env]}-{deployment_id.split('-')[0]}"


def stack_names(env: str, deployment_id: str) -> Dict[str, str]:
    prefix = name_prefix(env, deployment_id)
    return {
        "network": f"{prefix}-network",
        "fsx": f"{prefix}-fsx",
        "monitoring": f"{prefix}-monitoring",
        "cluster": f"{prefix}-cluster",  # ParallelCluster cluster name == its CloudFormation stack name
    }


def ownership_tags(env: str, deployment_id: str, creation_date: str) -> Dict[str, str]:
    validate_environment(env)
    validate_deployment_id(deployment_id)
    if not UTC_RE.match(creation_date):
        raise ValidationError(f"creation date must be UTC ISO-8601 (YYYY-MM-DDTHH:MM:SSZ): {creation_date!r}")
    return {
        "Project": PROJECT,
        "DeploymentId": deployment_id,
        "ManagedBy": MANAGED_BY,
        "CreatedByScript": "true",
        "Environment": env,
        "CreationDate": creation_date,
    }


def tags_to_list(tags: Dict[str, str]) -> List[Dict[str, str]]:
    return [{"Key": k, "Value": v} for k, v in sorted(tags.items())]


def tags_from_list(tag_list: List[Dict[str, str]] | None) -> Dict[str, str]:
    return {t["Key"]: t["Value"] for t in (tag_list or [])}


def canonical_json(data: Any) -> bytes:
    """Deterministic JSON encoding used for checksums and signatures."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
