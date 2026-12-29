import pytest

from hpcdeploy import common
from hpcdeploy.common import ValidationError


def test_deployment_ids_are_unique_uuid4():
    ids = {common.new_deployment_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(common.UUID4_RE.match(i) for i in ids)


def test_name_prefix_and_stacks_are_environment_specific():
    dep = "1a2b3c4d-1111-4222-8333-444455556666"
    assert common.name_prefix("staging", dep) == "hpc-stg-1a2b3c4d"
    assert common.name_prefix("production", dep) == "hpc-prd-1a2b3c4d"
    s = common.stack_names("staging", dep)
    assert set(s) == {"network", "fsx", "monitoring", "cluster"}
    assert all(v.startswith("hpc-stg-1a2b3c4d-") for v in s.values())


def test_ownership_tags_complete():
    tags = common.ownership_tags("production", "1a2b3c4d-1111-4222-8333-444455556666", "2026-12-29T18:00:00Z")
    assert tags == {"Project": "aws-hpc-parallelcluster", "DeploymentId": "1a2b3c4d-1111-4222-8333-444455556666",
                    "ManagedBy": "claude-code-automation", "CreatedByScript": "true", "Environment": "production",
                    "CreationDate": "2026-12-29T18:00:00Z"}


@pytest.mark.parametrize("bad", ["", "not-a-uuid", "1A2B3C4D-1111-4222-8333-444455556666",
                                 "1a2b3c4d-1111-1222-8333-444455556666"])
def test_bad_deployment_ids_rejected(bad):
    with pytest.raises(ValidationError):
        common.validate_deployment_id(bad)


def test_region_never_silently_changed():
    with pytest.raises(ValidationError):
        common.validate_region("us-west-2")
    assert common.validate_region("us-east-1") == "us-east-1"


def test_canonical_json_is_order_independent():
    assert common.canonical_json({"b": 1, "a": [1, 2]}) == common.canonical_json({"a": [1, 2], "b": 1})
