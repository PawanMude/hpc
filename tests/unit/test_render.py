import copy

import pytest
import yaml

from fixtures import CREATED, DEP, FSX_OUTPUTS, NETWORK_OUTPUTS
from hpcdeploy import config, render
from hpcdeploy.common import ValidationError

OUTPUTS = {**NETWORK_OUTPUTS, **FSX_OUTPUTS}


def values(env="staging", outputs=None):
    return render.build_values(config.load(env), env, DEP, CREATED, outputs or OUTPUTS, "example-registry-bucket")


@pytest.mark.parametrize("env", ["staging", "production"])
def test_rendered_config_passes_parallelcluster_schema(env):
    text = render.render(values(env))
    data = render.validate_rendered(text, f"hpc-{env[:3]}-1a2b3c4d-cluster")
    assert data["SharedStorage"][0]["FsxLustreSettings"] == {"FileSystemId": "fs-0aaaaaaaaaaaaaaa1"}
    assert data["SharedStorage"][0]["MountDir"] == "/fsx"
    q = data["Scheduling"]["SlurmQueues"][0]
    assert q["ComputeResources"][0]["Instances"][0]["InstanceType"] == "g4dn.xlarge"
    assert q["ComputeResources"][0]["MaxCount"] == 1
    tags = {t["Key"]: t["Value"] for t in data["Tags"]}
    assert tags["DeploymentId"] == DEP and tags["Environment"] == env


def test_no_placeholders_left():
    assert "${" not in render.render(values())


def test_creation_only_fsx_properties_rejected():
    text = render.render(values())
    data = yaml.safe_load(text)
    data["SharedStorage"][0]["FsxLustreSettings"]["StorageCapacity"] = 1200
    with pytest.raises(ValidationError, match="only FileSystemId"):
        render.validate_rendered(yaml.safe_dump(data), "hpc-stg-1a2b3c4d-cluster")


def test_parallelcluster_schema_itself_rejects_storage_capacity_with_filesystem_id():
    """Guards against our own check drifting: the upstream schema must also refuse it."""
    import os
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    from pcluster.schemas.cluster_schema import ClusterSchema
    data = yaml.safe_load(render.render(values()))
    data["SharedStorage"][0]["FsxLustreSettings"]["StorageCapacity"] = 1200
    with pytest.raises(Exception, match="storage_capacity"):
        ClusterSchema(cluster_name="x").load(data)


def test_bad_ids_rejected_before_rendering():
    bad = copy.deepcopy(OUTPUTS)
    bad["FileSystemId"] = "fs-not-hex"
    with pytest.raises(ValidationError):
        values(outputs=bad)


def test_ssh_restricted_to_vpc_and_no_key_pair():
    data = yaml.safe_load(render.render(values()))
    assert data["HeadNode"]["Ssh"] == {"AllowedIps": "10.20.0.0/16"}


def test_lustre_client_sg_on_head_and_queue():
    data = yaml.safe_load(render.render(values()))
    assert data["HeadNode"]["Networking"]["AdditionalSecurityGroups"] == ["sg-0aaaaaaaaaaaaaaa1"]
    assert data["Scheduling"]["SlurmQueues"][0]["Networking"]["AdditionalSecurityGroups"] == ["sg-0aaaaaaaaaaaaaaa1"]


def test_without_nat_queue_uses_public_subnet():
    cfg = config.load("staging")
    cfg["env"]["enable_nat_gateway"] = False
    v = render.build_values(cfg, "staging", DEP, CREATED, OUTPUTS, "example-registry-bucket")
    assert v["PRIVATE_SUBNET_ID"] == OUTPUTS["PublicSubnetId"]
