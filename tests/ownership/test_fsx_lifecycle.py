"""FSx for Lustre lifecycle is independent of ParallelCluster and of this repository."""
import re

from helpers import ROOT, load_cfn


def test_fsx_created_independently_and_retained():
    fs = load_cfn("infrastructure/fsx-lustre/fsx-lustre.yaml")["Resources"]["FileSystem"]
    assert fs["Type"] == "AWS::FSx::FileSystem"
    assert fs["DeletionPolicy"] == "Retain" and fs["UpdateReplacePolicy"] == "Retain"
    lc = fs["Properties"]["LustreConfiguration"]
    assert lc["DeploymentType"] == {"!Ref": "DeploymentType"}
    params = load_cfn("infrastructure/fsx-lustre/fsx-lustre.yaml")["Parameters"]
    assert params["DeploymentType"]["AllowedValues"] == ["SCRATCH_2"]
    assert params["StorageCapacity"]["Default"] == 1200


def test_cluster_mounts_existing_filesystem_by_id_only(root):
    import yaml
    data = yaml.safe_load((root / "config/cluster-config.yaml").read_text())
    (fsx,) = [s for s in data["SharedStorage"] if s["StorageType"] == "FsxLustre"]
    assert set(fsx["FsxLustreSettings"]) == {"FileSystemId"}
    assert "DeletionPolicy" not in fsx["FsxLustreSettings"]


def test_creation_role_cannot_delete_fsx():
    stmts = load_cfn("infrastructure/iam/control-plane-iam.yaml")["Resources"]["DeployRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    deny = [s for s in stmts if s["Effect"] == "Deny" and "fsx:DeleteFileSystem" in s.get("Action", [])]
    assert deny, "deploy role must explicitly deny fsx:DeleteFileSystem"


DESTRUCTIVE = re.compile(
    r"delete-cluster|delete-stack|delete-file-system|terminate-instances|delete-vpc|delete-subnet|"
    r"delete-nat-gateway|release-address|delete-security-group|delete_stack|delete_file_system|"
    r"terminate_instances|delete_vpc")


def test_creation_repository_contains_no_destruction_scripts():
    offenders = []
    for path in list((ROOT / "scripts").rglob("*.sh")) + list((ROOT / "hpcdeploy").rglob("*.py")) + list((ROOT / "workloads").rglob("*")):
        if path.is_file() and DESTRUCTIVE.search(path.read_text(errors="ignore")):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, f"destructive operations belong in hpc-terminate: {offenders}"
