"""Synthetic (clearly fake) deployment data for offline tests."""
DEP = "1a2b3c4d-1111-4222-8333-444455556666"
ACCOUNT = "111122223333"
CREATED = "2026-12-29T18:00:00Z"

NETWORK_OUTPUTS = {
    "DeploymentId": DEP, "VpcId": "vpc-0aaaaaaaaaaaaaaa1", "VpcCidr": "10.20.0.0/16", "AvailabilityZone": "us-east-1a",
    "PublicSubnetId": "subnet-0aaaaaaaaaaaaaaa1", "PrivateSubnetId": "subnet-0aaaaaaaaaaaaaaa2",
    "InternetGatewayId": "igw-0aaaaaaaaaaaaaaa1", "PublicRouteTableId": "rtb-0aaaaaaaaaaaaaaa1",
    "PrivateRouteTableId": "rtb-0aaaaaaaaaaaaaaa2", "NatGatewayId": "nat-0aaaaaaaaaaaaaaa1",
    "NatEipAllocationId": "eipalloc-0aaaaaaaaaaaaaaa1", "S3GatewayEndpointId": "vpce-0aaaaaaaaaaaaaaa1",
    "LustreClientSecurityGroupId": "sg-0aaaaaaaaaaaaaaa1",
}
FSX_OUTPUTS = {
    "DeploymentId": DEP, "FileSystemId": "fs-0aaaaaaaaaaaaaaa1", "FileSystemDnsName": "fs-0aaaaaaaaaaaaaaa1.fsx.us-east-1.amazonaws.com",
    "FileSystemMountName": "abcdefgh", "FsxSecurityGroupId": "sg-0aaaaaaaaaaaaaaa2", "SubnetId": "subnet-0aaaaaaaaaaaaaaa2",
    "VpcId": "vpc-0aaaaaaaaaaaaaaa1", "StorageCapacity": "1200", "DeploymentType": "SCRATCH_2",
}


def stack(key, name, outputs, resources):
    return {"stack_name": name, "stack_id": f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/{name}/0000",
            "outputs": outputs,
            "resources": [{"LogicalResourceId": l, "PhysicalResourceId": p, "ResourceType": t, "Timestamp": CREATED}
                          for l, p, t in resources]}


def stacks():
    return {
        "network": stack("network", "hpc-stg-1a2b3c4d-network", NETWORK_OUTPUTS, [
            ("Vpc", "vpc-0aaaaaaaaaaaaaaa1", "AWS::EC2::VPC"),
            ("PublicSubnet", "subnet-0aaaaaaaaaaaaaaa1", "AWS::EC2::Subnet"),
            ("PrivateSubnet", "subnet-0aaaaaaaaaaaaaaa2", "AWS::EC2::Subnet"),
            ("NatGateway", "nat-0aaaaaaaaaaaaaaa1", "AWS::EC2::NatGateway"),
            ("LustreClientSecurityGroup", "sg-0aaaaaaaaaaaaaaa1", "AWS::EC2::SecurityGroup"),
        ]),
        "fsx": stack("fsx", "hpc-stg-1a2b3c4d-fsx", FSX_OUTPUTS, [
            ("FileSystem", "fs-0aaaaaaaaaaaaaaa1", "AWS::FSx::FileSystem"),
            ("FsxSecurityGroup", "sg-0aaaaaaaaaaaaaaa2", "AWS::EC2::SecurityGroup"),
        ]),
        "monitoring": stack("monitoring", "hpc-stg-1a2b3c4d-monitoring", {}, [
            ("FsxFreeCapacityAlarm", "hpc-stg-1a2b3c4d-fsx-free-capacity-low", "AWS::CloudWatch::Alarm"),
        ]),
    }


def manifest_kwargs():
    from hpcdeploy.common import ownership_tags
    return dict(
        env="staging", deployment_id=DEP, account_id=ACCOUNT, region="us-east-1",
        repository="PawanMude/hpc", commit_sha="0" * 40, creation_date=CREATED,
        tags=ownership_tags("staging", DEP, CREATED), stacks=stacks(),
        cluster={"name": "hpc-stg-1a2b3c4d-cluster",
                 "stack_id": f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/hpc-stg-1a2b3c4d-cluster/0000",
                 "head_node_instance_id": "i-0aaaaaaaaaaaaaaa1", "compute_instance_ids": []},
        instances=[{"InstanceId": "i-0aaaaaaaaaaaaaaa1", "NodeType": "HeadNode"}],
        volumes=[{"VolumeId": "vol-0aaaaaaaaaaaaaaa1"}],
        cost_estimate={"hourly_usd": 0.88, "monthly_usd": 640.0},
    )
