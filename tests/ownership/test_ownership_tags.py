"""Every taggable environment resource carries the six ownership tags."""
import pytest

from helpers import ENV_TEMPLATES, REQUIRED_TAGS, load_cfn

TAGGABLE = {"AWS::EC2::VPC", "AWS::EC2::InternetGateway", "AWS::EC2::Subnet", "AWS::EC2::RouteTable",
            "AWS::EC2::EIP", "AWS::EC2::NatGateway", "AWS::EC2::SecurityGroup", "AWS::FSx::FileSystem",
            "AWS::CloudWatch::Alarm", "AWS::EC2::VPCEndpoint"}


def tag_keys(props):
    tags = props.get("Tags") or props.get("ResourceTags") or []
    return {t["Key"] for t in tags}


@pytest.mark.parametrize("template", ENV_TEMPLATES)
def test_all_taggable_resources_have_ownership_tags(template):
    res = load_cfn(template)["Resources"]
    checked = 0
    for name, r in res.items():
        if r["Type"] in TAGGABLE or r["Type"] == "AWS::Budgets::Budget":
            missing = REQUIRED_TAGS - tag_keys(r["Properties"])
            assert not missing, f"{template}:{name} missing tags {missing}"
            checked += 1
    assert checked > 0


@pytest.mark.parametrize("template", ENV_TEMPLATES)
def test_environment_templates_require_uuid_deployment_id(template):
    p = load_cfn(template)["Parameters"]["DeploymentId"]
    assert "4[0-9a-f]{3}" in p["AllowedPattern"]


def test_cluster_config_template_carries_ownership_tags(root):
    import yaml
    data = yaml.safe_load((root / "config/cluster-config.yaml").read_text())
    assert {t["Key"] for t in data["Tags"]} == REQUIRED_TAGS
