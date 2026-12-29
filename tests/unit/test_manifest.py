import json

import pytest

from fixtures import DEP, manifest_kwargs
from hpcdeploy import manifest
from hpcdeploy.common import ValidationError

SIGNER = manifest.LocalHmacSigner(b"unit-test-key")


def build():
    return manifest.build_manifest(**manifest_kwargs())


def test_manifest_contains_required_contract_fields():
    m = build()
    for key in manifest.REQUIRED_TOP:
        assert key in m
    assert m["fsx"]["file_system_id"] == "fs-0aaaaaaaaaaaaaaa1"
    assert m["fsx"]["arn"] == "arn:aws:fsx:us-east-1:111122223333:file-system/fs-0aaaaaaaaaaaaaaa1"
    assert m["fsx"]["security_group_id"] == "sg-0aaaaaaaaaaaaaaa2"
    assert m["network"]["vpc_id"] == "vpc-0aaaaaaaaaaaaaaa1"
    assert m["cluster"]["name"] == "hpc-stg-1a2b3c4d-cluster"
    types = {r["type"] for r in m["resources"]}
    assert {"AWS::FSx::FileSystem", "AWS::EC2::VPC", "AWS::ParallelCluster::Cluster", "AWS::EC2::Instance",
            "AWS::EC2::Volume"} <= types


def test_fsx_filesystem_has_its_own_deletion_phase():
    m = build()
    fs = [r for r in m["resources"] if r["type"] == "AWS::FSx::FileSystem"][0]
    assert fs["deletion_phase"] == "fsx-filesystem"
    phases = [r["deletion_phase"] for r in m["resources"]]
    assert phases == sorted(phases, key=manifest.PHASES.index), "resources sorted in deletion order"


def test_seal_and_verify_round_trip():
    m = build()
    sealed = manifest.seal(m, SIGNER)
    out = manifest.verify(sealed["body"], sealed["sha256"], sealed["signature"], SIGNER)
    assert out["deployment_id"] == DEP


def test_tampered_manifest_detected():
    sealed = manifest.seal(build(), SIGNER)
    body = json.loads(sealed["body"])
    body["fsx"]["file_system_id"] = "fs-0bbbbbbbbbbbbbbb9"
    tampered = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ValidationError, match="checksum"):
        manifest.verify(tampered, sealed["sha256"], sealed["signature"], SIGNER)


def test_recomputed_checksum_still_fails_signature():
    from hpcdeploy.common import sha256_hex
    sealed = manifest.seal(build(), SIGNER)
    body = json.loads(sealed["body"])
    body["resources"].append({**body["resources"][0], "id": "vpc-0ffffffffffffffff"})
    tampered = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ValidationError, match="signature"):
        manifest.verify(tampered, sha256_hex(tampered), sealed["signature"], SIGNER)


def test_wrong_key_fails():
    sealed = manifest.seal(build(), SIGNER)
    with pytest.raises(ValidationError, match="signature is invalid"):
        manifest.verify(sealed["body"], sealed["sha256"], sealed["signature"], manifest.LocalHmacSigner(b"other"))


def test_tag_mismatch_rejected():
    kw = manifest_kwargs()
    kw["tags"] = {**kw["tags"], "DeploymentId": "2b2b2b2b-1111-4222-8333-444455556666"}
    with pytest.raises(ValidationError):
        manifest.build_manifest(**kw)


def test_wrong_region_rejected():
    kw = manifest_kwargs()
    kw["region"] = "us-west-2"
    with pytest.raises(ValidationError):
        manifest.build_manifest(**kw)


def test_registry_paths_are_environment_specific():
    s = manifest.registry_keys("staging", DEP)
    p = manifest.registry_keys("production", DEP)
    assert s["manifest"].startswith("manifests/staging/") and p["manifest"].startswith("manifests/production/")
    assert s["pointer"] == "manifests/staging/current.json"
