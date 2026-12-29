"""Offline integration tests against moto (mocked AWS). Never touches a real account."""
import json

import boto3
import pytest
from moto import mock_aws

from fixtures import DEP, manifest_kwargs
from hpcdeploy import manifest


@pytest.fixture
def aws():
    with mock_aws():
        yield


def _hmac_key(kms):
    try:
        return kms.create_key(KeySpec="HMAC_256", KeyUsage="GENERATE_VERIFY_MAC")["KeyMetadata"]["Arn"]
    except Exception as exc:  # pragma: no cover - older moto
        pytest.skip(f"moto lacks HMAC keys: {exc}")


def test_manifest_store_and_verify_with_kms_hmac(aws):
    s3 = boto3.client("s3", region_name="us-east-1")
    kms = boto3.client("kms", region_name="us-east-1")
    s3.create_bucket(Bucket="registry-test")
    s3.put_bucket_versioning(Bucket="registry-test", VersioningConfiguration={"Status": "Enabled"})
    signer = manifest.KmsSigner(kms, _hmac_key(kms))
    m = manifest.build_manifest(**manifest_kwargs())
    sealed = manifest.seal(m, signer)
    keys = manifest.store(s3, "registry-test", m, sealed)

    body = s3.get_object(Bucket="registry-test", Key=keys["manifest"])["Body"].read()
    digest = s3.get_object(Bucket="registry-test", Key=keys["sha256"])["Body"].read().decode()
    sig = json.loads(s3.get_object(Bucket="registry-test", Key=keys["signature"])["Body"].read())
    pointer = json.loads(s3.get_object(Bucket="registry-test", Key=keys["pointer"])["Body"].read())
    assert manifest.verify(body, digest, sig, signer)["deployment_id"] == DEP
    assert pointer["deployment_id"] == DEP and pointer["sha256"] == digest


def test_overwritten_manifest_is_detected_and_old_version_kept(aws):
    s3 = boto3.client("s3", region_name="us-east-1")
    kms = boto3.client("kms", region_name="us-east-1")
    s3.create_bucket(Bucket="registry-test")
    s3.put_bucket_versioning(Bucket="registry-test", VersioningConfiguration={"Status": "Enabled"})
    signer = manifest.KmsSigner(kms, _hmac_key(kms))
    m = manifest.build_manifest(**manifest_kwargs())
    sealed = manifest.seal(m, signer)
    keys = manifest.store(s3, "registry-test", m, sealed)
    forged = json.loads(sealed["body"])
    forged["fsx"]["file_system_id"] = "fs-0ccccccccccccccc3"
    s3.put_object(Bucket="registry-test", Key=keys["manifest"], Body=json.dumps(forged).encode())
    body = s3.get_object(Bucket="registry-test", Key=keys["manifest"])["Body"].read()
    with pytest.raises(Exception, match="checksum"):
        manifest.verify(body, sealed["sha256"], sealed["signature"], signer)
    versions = [v for v in s3.list_object_versions(Bucket="registry-test", Prefix=keys["manifest"])["Versions"]
                if v["Key"] == keys["manifest"]]
    assert len(versions) == 2, "versioning keeps the genuine manifest recoverable"


def test_conflict_check_stops_on_existing_stack(aws, tmp_path, monkeypatch):
    from hpcdeploy import cli
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    cli.main(["new-deployment", "--env", "staging"])
    dep = json.loads((tmp_path / "state/staging/deployment.json").read_text())
    cfn = boto3.client("cloudformation", region_name="us-east-1")
    cfn.create_stack(StackName=dep["stacks"]["network"], TemplateBody=json.dumps({
        "Resources": {"T": {"Type": "AWS::SNS::Topic"}}}))
    assert cli.main(["conflict-check", "--env", "staging"]) == 3
    report = (tmp_path / "reports/staging-conflict-report.md").read_text()
    assert "already exists" in report and "Nothing was created" in report


def test_conflict_check_passes_on_clean_account(aws, tmp_path, monkeypatch):
    from hpcdeploy import cli
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    cli.main(["new-deployment", "--env", "staging"])
    assert cli.main(["conflict-check", "--env", "staging"]) == 0
