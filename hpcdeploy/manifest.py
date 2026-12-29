"""Deployment manifest: build, checksum, sign and store.

Contract (shared with hpc-terminate): contracts/manifest-v1.md.
The manifest is canonical JSON. Integrity is protected two ways:
  * SHA-256 of the canonical bytes, stored next to the manifest;
  * a KMS HMAC (HMAC_SHA_256) over "project|environment|deployment_id|sha256".
The deploy role can GenerateMac; termination roles can only VerifyMac, so hpc-terminate
can detect tampering but cannot forge a manifest.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any, Dict, Iterable, List, Optional

from .common import (PROJECT, REGION, ValidationError, canonical_json, sha256_hex,
                     utc_now, validate_deployment_id, validate_environment, validate_region,
                     ACCOUNT_RE)

SCHEMA_VERSION = "1.0"
MAC_ALGORITHM = "HMAC_SHA_256"

# Deletion phases, in the order hpc-terminate executes them.
PHASES = ["quiesce", "cluster", "fsx-filesystem", "fsx-stack", "monitoring-stack", "network-stack"]
PHASE_DEPENDENCIES = {
    "cluster": ["network-stack", "fsx-filesystem"],
    "fsx-filesystem": ["network-stack", "fsx-stack"],
    "fsx-stack": ["network-stack"],
    "monitoring-stack": ["fsx-filesystem"],
    "network-stack": [],
}
STACK_PHASE = {"network": "network-stack", "fsx": "fsx-stack", "monitoring": "monitoring-stack",
               "cluster": "cluster"}


# ---------------------------------------------------------------- signing
class Signer:
    """Interface: generate/verify a MAC over a short message."""

    key_id = "unset"

    def generate_mac(self, message: bytes) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def verify_mac(self, message: bytes, mac: bytes) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


class KmsSigner(Signer):
    def __init__(self, kms_client, key_arn: str):
        self.kms = kms_client
        self.key_id = key_arn

    def generate_mac(self, message: bytes) -> bytes:
        resp = self.kms.generate_mac(KeyId=self.key_id, Message=message, MacAlgorithm=MAC_ALGORITHM)
        return resp["Mac"]

    def verify_mac(self, message: bytes, mac: bytes) -> bool:
        try:
            resp = self.kms.verify_mac(KeyId=self.key_id, Message=message, Mac=mac,
                                       MacAlgorithm=MAC_ALGORITHM)
        except self.kms.exceptions.KMSInvalidMacException:
            return False
        return bool(resp.get("MacValid"))


class LocalHmacSigner(Signer):
    """For unit tests only."""

    def __init__(self, key: bytes, key_id: str = "local-test-key"):
        self._key = key
        self.key_id = key_id

    def generate_mac(self, message: bytes) -> bytes:
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def verify_mac(self, message: bytes, mac: bytes) -> bool:
        return hmac.compare_digest(self.generate_mac(message), mac)


def mac_message(env: str, deployment_id: str, digest: str) -> bytes:
    return f"{PROJECT}|{env}|{deployment_id}|{digest}".encode("ascii")


# ---------------------------------------------------------------- building
def _resource_entries(stack_key: str, stack: Dict[str, Any], created_at: str) -> List[Dict[str, Any]]:
    entries = []
    for res in stack.get("resources", []):
        rtype = res["ResourceType"]
        phase = STACK_PHASE[stack_key]
        if rtype == "AWS::FSx::FileSystem":
            phase = "fsx-filesystem"
        entries.append({
            "type": rtype,
            "id": res["PhysicalResourceId"],
            "logical_id": res["LogicalResourceId"],
            "stack": stack_key,
            "stack_id": stack["stack_id"],
            "created_at": res.get("Timestamp", created_at),
            "ownership": "OWNED",
            "deletion_eligible": True,
            "deletion_phase": phase,
        })
    return entries


def build_manifest(*, env: str, deployment_id: str, account_id: str, region: str,
                   repository: str, commit_sha: str, creation_date: str,
                   tags: Dict[str, str], stacks: Dict[str, Dict[str, Any]],
                   cluster: Dict[str, Any], instances: Iterable[Dict[str, Any]],
                   volumes: Iterable[Dict[str, Any]], cost_estimate: Dict[str, Any],
                   protected_resources: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    validate_environment(env)
    validate_deployment_id(deployment_id)
    validate_region(region)
    if not ACCOUNT_RE.match(account_id):
        raise ValidationError(f"invalid AWS account id {account_id!r}")
    if tags.get("DeploymentId") != deployment_id or tags.get("Environment") != env:
        raise ValidationError("ownership tags do not match deployment id / environment")
    for key in ("network", "fsx"):
        if key not in stacks:
            raise ValidationError(f"manifest requires the {key} stack")

    net = stacks["network"]["outputs"]
    fsx_out = stacks["fsx"]["outputs"]
    resources: List[Dict[str, Any]] = []
    for key, stack in stacks.items():
        resources.extend(_resource_entries(key, stack, creation_date))

    if cluster:
        resources.append({
            "type": "AWS::ParallelCluster::Cluster", "id": cluster["name"], "logical_id": "Cluster",
            "stack": "cluster", "stack_id": cluster["stack_id"], "created_at": cluster.get("created_at", creation_date),
            "ownership": "OWNED", "deletion_eligible": True, "deletion_phase": "cluster",
        })
    for inst in instances:
        resources.append({
            "type": "AWS::EC2::Instance", "id": inst["InstanceId"], "logical_id": inst.get("NodeType", "Node"),
            "stack": "cluster", "stack_id": cluster.get("stack_id", ""), "created_at": inst.get("LaunchTime", creation_date),
            "ownership": "OWNED", "deletion_eligible": True, "deletion_phase": "cluster",
        })
    for vol in volumes:
        resources.append({
            "type": "AWS::EC2::Volume", "id": vol["VolumeId"], "logical_id": vol.get("Attachment", "RootVolume"),
            "stack": "cluster", "stack_id": cluster.get("stack_id", ""), "created_at": vol.get("CreateTime", creation_date),
            "ownership": "OWNED", "deletion_eligible": True, "deletion_phase": "cluster",
        })

    fs_id = fsx_out["FileSystemId"]
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "project": PROJECT,
        "environment": env,
        "deployment_id": deployment_id,
        "aws_account_id": account_id,
        "aws_region": region,
        "source": {"repository": repository, "commit_sha": commit_sha},
        "created_at": creation_date,
        "manifest_written_at": utc_now(),
        "tags": dict(sorted(tags.items())),
        "stacks": {k: {"stack_name": v["stack_name"], "stack_id": v["stack_id"],
                       "outputs": dict(sorted(v.get("outputs", {}).items()))}
                   for k, v in sorted(stacks.items())},
        "network": {
            "vpc_id": net["VpcId"],
            "vpc_cidr": net.get("VpcCidr"),
            "availability_zone": net.get("AvailabilityZone"),
            "public_subnet_id": net["PublicSubnetId"],
            "private_subnet_id": net["PrivateSubnetId"],
            "internet_gateway_id": net["InternetGatewayId"],
            "nat_gateway_id": net.get("NatGatewayId", "none"),
            "nat_eip_allocation_id": net.get("NatEipAllocationId", "none"),
            "route_table_ids": [net["PublicRouteTableId"], net["PrivateRouteTableId"]],
            "s3_gateway_endpoint_id": net.get("S3GatewayEndpointId"),
            "lustre_client_security_group_id": net["LustreClientSecurityGroupId"],
        },
        "fsx": {
            "file_system_id": fs_id,
            "arn": f"arn:aws:fsx:{region}:{account_id}:file-system/{fs_id}",
            "security_group_id": fsx_out["FsxSecurityGroupId"],
            "subnet_ids": [fsx_out["SubnetId"]],
            "vpc_id": fsx_out["VpcId"],
            "deployment_type": fsx_out.get("DeploymentType", "SCRATCH_2"),
            "storage_capacity_gib": int(fsx_out.get("StorageCapacity", 1200)),
            "dns_name": fsx_out.get("FileSystemDnsName"),
            "mount_name": fsx_out.get("FileSystemMountName"),
            "mount_dir": "/fsx",
            "lifecycle": "independent (not managed by ParallelCluster)",
        },
        "cluster": cluster or {},
        "resources": sorted(resources, key=lambda r: (PHASES.index(r["deletion_phase"]), r["type"], r["id"])),
        "phase_dependencies": PHASE_DEPENDENCIES,
        "protected_resources": protected_resources or [],
        "cost_estimate": cost_estimate,
    }
    validate_manifest(manifest)
    return manifest


REQUIRED_TOP = ["schema_version", "project", "environment", "deployment_id", "aws_account_id",
                "aws_region", "source", "created_at", "tags", "stacks", "network", "fsx",
                "resources", "phase_dependencies", "cost_estimate"]


def validate_manifest(m: Dict[str, Any]) -> None:
    missing = [k for k in REQUIRED_TOP if k not in m]
    if missing:
        raise ValidationError(f"manifest missing keys: {missing}")
    if m["schema_version"] != SCHEMA_VERSION or m["project"] != PROJECT:
        raise ValidationError("manifest schema/project mismatch")
    validate_environment(m["environment"])
    validate_deployment_id(m["deployment_id"])
    validate_region(m["aws_region"])
    if m["tags"].get("DeploymentId") != m["deployment_id"]:
        raise ValidationError("manifest tags DeploymentId mismatch")
    ids = [r["id"] for r in m["resources"]]
    if len(ids) != len(set(ids)):
        raise ValidationError("duplicate resource ids in manifest")
    fs_entries = [r for r in m["resources"] if r["type"] == "AWS::FSx::FileSystem"]
    if len(fs_entries) != 1 or fs_entries[0]["id"] != m["fsx"]["file_system_id"]:
        raise ValidationError("manifest must contain exactly the one FSx file system it describes")
    for r in m["resources"]:
        if r["deletion_phase"] not in PHASES:
            raise ValidationError(f"unknown deletion phase {r['deletion_phase']}")


# ---------------------------------------------------------------- integrity
def seal(manifest: Dict[str, Any], signer: Signer) -> Dict[str, Any]:
    """Return {'body': bytes, 'sha256': str, 'signature': dict}."""
    validate_manifest(manifest)
    body = canonical_json(manifest)
    digest = sha256_hex(body)
    message = mac_message(manifest["environment"], manifest["deployment_id"], digest)
    mac = signer.generate_mac(message)
    signature = {
        "algorithm": MAC_ALGORITHM,
        "key_id": signer.key_id,
        "message": message.decode("ascii"),
        "mac_b64": base64.b64encode(mac).decode("ascii"),
        "signed_at": utc_now(),
    }
    return {"body": body, "sha256": digest, "signature": signature}


def verify(body: bytes, sha256: str, signature: Dict[str, Any], signer: Signer) -> Dict[str, Any]:
    digest = sha256_hex(body)
    if digest != sha256.strip():
        raise ValidationError("manifest checksum mismatch: manifest was modified")
    manifest = json.loads(body)
    expected = mac_message(manifest["environment"], manifest["deployment_id"], digest)
    if signature.get("message") != expected.decode("ascii"):
        raise ValidationError("signature message does not match manifest contents")
    if not signer.verify_mac(expected, base64.b64decode(signature["mac_b64"])):
        raise ValidationError("manifest signature is invalid")
    validate_manifest(manifest)
    return manifest


def registry_keys(env: str, deployment_id: str) -> Dict[str, str]:
    base = f"manifests/{env}/{deployment_id}"
    return {
        "manifest": f"{base}/manifest.json",
        "sha256": f"{base}/manifest.json.sha256",
        "signature": f"{base}/manifest.json.sig.json",
        "pointer": f"manifests/{env}/current.json",
    }


def store(s3_client, bucket: str, manifest: Dict[str, Any], sealed: Dict[str, Any]) -> Dict[str, str]:
    """Write manifest, checksum, signature and the environment's current pointer."""
    env, dep = manifest["environment"], manifest["deployment_id"]
    keys = registry_keys(env, dep)
    # No SSE header: the bucket's default encryption (customer-managed KMS key) applies.
    common = {"Bucket": bucket}
    s3_client.put_object(Key=keys["manifest"], Body=sealed["body"], ContentType="application/json",
                         ChecksumAlgorithm="SHA256", **common)
    s3_client.put_object(Key=keys["sha256"], Body=sealed["sha256"].encode(), ContentType="text/plain", **common)
    s3_client.put_object(Key=keys["signature"], Body=json.dumps(sealed["signature"], indent=2).encode(),
                         ContentType="application/json", **common)
    pointer = {"environment": env, "deployment_id": dep, "manifest_key": keys["manifest"],
               "sha256": sealed["sha256"], "updated_at": utc_now()}
    s3_client.put_object(Key=keys["pointer"], Body=json.dumps(pointer, indent=2).encode(),
                         ContentType="application/json", **common)
    return keys


def estimate_summary(cost: Dict[str, Any]) -> Dict[str, Any]:
    return {"hourly_usd": round(cost["hourly_usd"], 4), "monthly_usd": round(cost["monthly_usd"], 2),
            "pricing_retrieved_at": cost.get("pricing_retrieved_at"), "pricing_source": cost.get("pricing_source")}


__all__ = ["build_manifest", "validate_manifest", "seal", "verify", "store", "registry_keys",
           "KmsSigner", "LocalHmacSigner", "PHASES", "REGION"]
