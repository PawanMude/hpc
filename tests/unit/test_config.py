import copy

import pytest

from hpcdeploy import config
from hpcdeploy.common import ValidationError


@pytest.mark.parametrize("env", ["staging", "production"])
def test_configs_load(env):
    cfg = config.load(env)
    assert cfg["region"] == "us-east-1"
    assert cfg["fsx"] == {"deployment_type": "SCRATCH_2", "storage_capacity_gib": 1200, "mount_dir": "/fsx"}
    assert cfg["gpu"]["preferred_instance_type"] == "g4dn.xlarge"
    assert cfg["env"]["environment"] == env


def test_environment_cidrs_do_not_overlap():
    assert config.other_env_cidrs_do_not_overlap()


@pytest.mark.parametrize("mutate,msg", [
    (lambda c: c.__setitem__("region", "us-west-2"), "region"),
    (lambda c: c["fsx"].__setitem__("storage_capacity_gib", 1000), "storage_capacity"),
    (lambda c: c["fsx"].__setitem__("deployment_type", "PERSISTENT_2"), "SCRATCH_2"),
    (lambda c: c["gpu"].__setitem__("max_count", 2), "one GPU"),
    (lambda c: c["env"].__setitem__("private_subnet_cidr", "10.99.0.0/20"), "not inside"),
])
def test_invalid_config_rejected(mutate, msg):
    cfg = copy.deepcopy(config.load("staging"))
    mutate(cfg)
    with pytest.raises(ValidationError, match=msg):
        config.validate(cfg, "staging")


def test_scratch2_capacity_rules():
    assert 1200 in config.FSX_SCRATCH2_ALLOWED and 2400 in config.FSX_SCRATCH2_ALLOWED
    assert 4800 in config.FSX_SCRATCH2_ALLOWED and 3600 not in config.FSX_SCRATCH2_ALLOWED
