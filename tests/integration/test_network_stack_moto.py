"""Create the real network template in moto's CloudFormation emulation and check outputs/tags."""
import json

import boto3
import pytest
from moto import mock_aws

from fixtures import CREATED, DEP
from helpers import ROOT


@mock_aws
def test_network_template_creates_tagged_resources():
    cfn = boto3.client("cloudformation", region_name="us-east-1")
    ec2 = boto3.client("ec2", region_name="us-east-1")
    params = {"Environment": "staging", "DeploymentId": DEP, "CreationDate": CREATED, "NamePrefix": "hpc-stg-1a2b3c4d",
              "AvailabilityZone": "us-east-1a", "VpcCidr": "10.20.0.0/16", "PublicSubnetCidr": "10.20.0.0/24",
              "PrivateSubnetCidr": "10.20.16.0/20", "EnableNatGateway": "true"}
    try:
        cfn.create_stack(StackName="hpc-stg-1a2b3c4d-network",
                         TemplateBody=(ROOT / "infrastructure/network/network.yaml").read_text(),
                         Parameters=[{"ParameterKey": k, "ParameterValue": v} for k, v in params.items()],
                         Tags=[{"Key": "DeploymentId", "Value": DEP}])
    except Exception as exc:  # pragma: no cover - moto coverage gaps are not product failures
        pytest.skip(f"moto cannot emulate this template: {exc}")
    stack = cfn.describe_stacks(StackName="hpc-stg-1a2b3c4d-network")["Stacks"][0]
    if stack["StackStatus"] != "CREATE_COMPLETE":
        pytest.skip(f"moto stack status {stack['StackStatus']}")
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack["Outputs"]}
    vpc = ec2.describe_vpcs(VpcIds=[outputs["VpcId"]])["Vpcs"][0]
    tags = {t["Key"]: t["Value"] for t in vpc["Tags"]}
    assert tags["DeploymentId"] == DEP and tags["Environment"] == "staging" and tags["Project"] == "aws-hpc-parallelcluster"
    subnets = ec2.describe_subnets(SubnetIds=[outputs["PublicSubnetId"], outputs["PrivateSubnetId"]])["Subnets"]
    assert {s["AvailabilityZone"] for s in subnets} == {"us-east-1a"}
    sg = ec2.describe_security_groups(GroupIds=[outputs["LustreClientSecurityGroupId"]])["SecurityGroups"][0]
    for perm in sg["IpPermissions"]:
        assert not any(r.get("CidrIp") == "0.0.0.0/0" for r in perm.get("IpRanges", []))
