"""Static security checks on IAM, security groups, storage and CI."""
import re

import pytest

from helpers import ALL_TEMPLATES, ROOT, load_cfn


def statements(template):
    for name, r in load_cfn(template)["Resources"].items():
        props = r.get("Properties", {})
        docs = [p["PolicyDocument"] for p in props.get("Policies", [])]
        if "PolicyDocument" in props and r["Type"] == "AWS::IAM::ManagedPolicy":
            docs.append(props["PolicyDocument"])
        for doc in docs:
            for s in doc["Statement"]:
                yield name, s


def as_list(v):
    return v if isinstance(v, list) else [v]


@pytest.mark.parametrize("template", [t for t in ALL_TEMPLATES if "iam" in t])
def test_no_full_admin_statements(template):
    for name, s in statements(template):
        if s["Effect"] != "Allow":
            continue
        assert "*" not in as_list(s.get("Action", [])), f"{name}: Action '*'"
        assert "iam:*" not in as_list(s.get("Action", [])), f"{name}: iam:*"


def test_iam_writes_limited_to_parallelcluster_path():
    for name, s in statements("infrastructure/iam/control-plane-iam.yaml"):
        acts = as_list(s.get("Action", []))
        if s["Effect"] == "Allow" and any(a in ("iam:CreateRole", "iam:DeleteRole", "iam:PutRolePolicy") for a in acts):
            for res in as_list(s["Resource"]):
                text = str(res)
                assert "role/parallelcluster/" in text or "aws-service-role" in text, f"{name}: {text}"


def test_static_role_has_no_infrastructure_permissions():
    for name, s in statements("infrastructure/iam/control-plane-iam.yaml"):
        if name != "StaticCheckRole" or s["Effect"] != "Allow":
            continue
        for a in as_list(s["Action"]):
            assert a.split(":")[0] in {"logs", "s3", "pricing", "kms", "cloudformation"}, a
            assert a not in ("cloudformation:CreateStack", "cloudformation:DeleteStack")


def test_validate_role_can_only_run_commands_on_project_instances():
    for name, s in statements("infrastructure/iam/control-plane-iam.yaml"):
        if name == "ValidateRole" and s.get("Sid") == "RunCommandOnProjectInstancesOnly":
            assert s["Condition"]["StringEquals"]["ssm:resourceTag/Project"] == {"!Ref": "Project"}


def test_teardown_trigger_can_only_start_staging_destroy():
    for name, s in statements("infrastructure/iam/control-plane-iam.yaml"):
        if name == "TeardownTriggerRole" and s.get("Sid") == "StartStagingDestroyPipelineOnly":
            assert "StagingDestroyPipelineName" in str(s["Resource"])
            assert "production" not in str(s["Resource"]).lower()


def test_no_security_group_allows_internet_ingress():
    for t in ALL_TEMPLATES:
        for name, r in load_cfn(t)["Resources"].items():
            props = r.get("Properties", {})
            for rule in props.get("SecurityGroupIngress", []) + ([props] if r["Type"] == "AWS::EC2::SecurityGroupIngress" else []):
                assert rule.get("CidrIp") != "0.0.0.0/0", f"{t}:{name}"
                assert rule.get("CidrIpv6") != "::/0", f"{t}:{name}"


def test_fsx_security_group_rules_are_lustre_ports_only():
    res = load_cfn("infrastructure/fsx-lustre/fsx-lustre.yaml")["Resources"]
    rules = [r["Properties"] for r in res.values() if r["Type"] in ("AWS::EC2::SecurityGroupIngress", "AWS::EC2::SecurityGroupEgress")]
    ports = sorted({(p["FromPort"], p["ToPort"]) for p in rules})
    assert ports == [(988, 988), (1018, 1023)]
    for p in rules:
        assert p["IpProtocol"] == "tcp"
        assert "CidrIp" not in p, "Lustre rules must reference security groups, not CIDRs"
    # 1021, 1022, 1023 (ParallelCluster guide) are inside 1018-1023 (FSx guide)
    assert all(1018 <= port <= 1023 for port in (1021, 1022, 1023))


def test_registry_bucket_is_private_encrypted_versioned_and_tls_only():
    res = load_cfn("infrastructure/control-plane/manifest-registry.yaml")["Resources"]
    b = res["RegistryBucket"]["Properties"]
    assert b["VersioningConfiguration"]["Status"] == "Enabled"
    assert all(b["PublicAccessBlockConfiguration"].values())
    assert b["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "aws:kms"
    sids = {s["Sid"] for s in res["RegistryBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]}
    assert {"DenyInsecureTransport", "DenyDeletingManifestsEvidenceAndReports", "DenyBucketDeletionAndPolicyChanges"} <= sids
    assert res["RegistryBucket"]["DeletionPolicy"] == "Retain"


def test_manifest_signing_and_teardown_keys_are_separate_hmac_keys():
    res = load_cfn("infrastructure/control-plane/manifest-registry.yaml")["Resources"]
    for key in ("ManifestSigningKey", "TeardownSigningKey"):
        assert res[key]["Properties"]["KeySpec"] == "HMAC_256"
        assert res[key]["Properties"]["KeyUsage"] == "GENERATE_VERIFY_MAC"


def test_root_volumes_encrypted_and_imds_v2(root):
    import yaml
    data = yaml.safe_load((root / "config/cluster-config.yaml").read_text())
    assert data["HeadNode"]["LocalStorage"]["RootVolume"]["Encrypted"] is True
    assert data["Scheduling"]["SlurmQueues"][0]["ComputeSettings"]["LocalStorage"]["RootVolume"]["Encrypted"] is True
    assert data["HeadNode"]["Imds"]["Secured"] is True
    assert "KeyName" not in data["HeadNode"].get("Ssh", {})


USES = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.M)


def test_github_actions_pinned_to_commit_shas():
    for wf in (ROOT / ".github/workflows").glob("*.yml"):
        for ref in USES.findall(wf.read_text()):
            assert re.search(r"@[0-9a-f]{40}$", ref), f"{wf.name}: {ref} is not pinned to a commit SHA"
