"""boto3 session helpers: region enforcement, retries for transient failures."""
from __future__ import annotations

from typing import Any, Dict, List

from .common import REGION, ValidationError, get_logger, tags_from_list

log = get_logger("hpcdeploy.aws")


def session(region: str = REGION):
    import boto3  # pylint: disable=import-outside-toplevel
    from botocore.config import Config  # pylint: disable=import-outside-toplevel
    if region != REGION:
        raise ValidationError(f"refusing region {region}; only {REGION} is allowed")
    sess = boto3.session.Session(region_name=region)
    cfg = Config(retries={"max_attempts": 10, "mode": "adaptive"}, connect_timeout=10, read_timeout=60)
    return sess, cfg


def client(name: str, region: str = REGION):
    sess, cfg = session(region)
    # The Price List API is only served from a few regions; us-east-1 is one of them.
    return sess.client(name, config=cfg)


def account_id() -> str:
    return client("sts").get_caller_identity()["Account"]


def describe_stack(cfn, stack_name: str) -> Dict[str, Any]:
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    resources: List[Dict[str, Any]] = []
    paginator = cfn.get_paginator("list_stack_resources")
    for page in paginator.paginate(StackName=stack["StackId"]):
        for r in page["StackResourceSummaries"]:
            resources.append({
                "LogicalResourceId": r["LogicalResourceId"],
                "PhysicalResourceId": r.get("PhysicalResourceId", ""),
                "ResourceType": r["ResourceType"],
                "ResourceStatus": r["ResourceStatus"],
                "Timestamp": r["LastUpdatedTimestamp"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    return {
        "stack_name": stack["StackName"],
        "stack_id": stack["StackId"],
        "status": stack["StackStatus"],
        "created_at": stack["CreationTime"].strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tags": tags_from_list(stack.get("Tags")),
        "outputs": {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])},
        "resources": resources,
    }


def stack_exists(cfn, stack_name: str) -> bool:
    from botocore.exceptions import ClientError  # pylint: disable=import-outside-toplevel
    try:
        stacks = cfn.describe_stacks(StackName=stack_name)["Stacks"]
    except ClientError as exc:
        if "does not exist" in str(exc):
            return False
        raise
    return any(s["StackStatus"] != "DELETE_COMPLETE" for s in stacks)
