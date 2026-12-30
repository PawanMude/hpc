import importlib.util
import subprocess
import sys

import yaml

from helpers import ROOT, _Loader, load_cfn

WITH_STAGING = [
    "Source", "StaticValidation", "SecurityChecks", "InfrastructureTests", "StagingDeployment",
    "ClusterValidation", "SlurmWorkload", "FsxValidation", "GpuValidation", "EvidenceCollection",
    "CostReport", "StagingTeardownReadiness", "StagingTerminationApproval", "StagingTermination",
    "ProductionReadiness", "ProductionDeploymentApproval", "ProductionDeployment", "ProductionValidation",
    "FinalDeploymentEvidence",
]
PRODUCTION_ONLY = [
    "Source", "StaticValidation", "SecurityChecks", "InfrastructureTests", "ProductionReadiness",
    "ProductionDeploymentApproval", "ProductionDeployment", "ProductionValidation", "FinalDeploymentEvidence",
]


def _gen():
    spec = importlib.util.spec_from_file_location("gen_pipeline", ROOT / "scripts/lib/gen_pipeline.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _props(doc):
    return doc["Resources"]["DeployPipeline"]["Properties"]


def committed():
    return _props(load_cfn("infrastructure/codepipeline/deploy-pipeline.yaml"))


def both_variants():
    gen = _gen()
    out = []
    for flag in (True, False):
        doc = yaml.load(gen.render(with_staging=flag), Loader=_Loader)  # noqa: S506 - SafeLoader subclass
        out.append(_props(doc))
    return out


def names(p):
    return [s["Name"] for s in p["Stages"]]


def test_generator_and_template_in_sync():
    r = subprocess.run([sys.executable, str(ROOT / "scripts/lib/gen_pipeline.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_committed_template_follows_config_switch():
    cfg = yaml.safe_load((ROOT / "config/deployment-config.yaml").read_text())
    expected = WITH_STAGING if cfg["pipeline"]["staging_enabled"] else PRODUCTION_ONLY
    assert names(committed()) == expected


def test_staging_variant_has_nineteen_stages_in_required_order():
    with_staging, production_only = both_variants()
    assert names(with_staging) == WITH_STAGING
    assert names(production_only) == PRODUCTION_ONLY


def test_production_only_variant_touches_no_staging():
    _, production_only = both_variants()
    for stage in production_only["Stages"]:
        assert "Staging" not in stage["Name"]
        for action in stage["Actions"]:
            env_vars = str(action.get("Configuration", {}).get("EnvironmentVariables", ""))
            assert "staging" not in env_vars.lower()


def test_production_always_behind_manual_approval():
    for p in both_variants():
        n = names(p)
        assert n.index("ProductionReadiness") < n.index("ProductionDeploymentApproval") < n.index("ProductionDeployment")
        approval = p["Stages"][n.index("ProductionDeploymentApproval")]["Actions"][0]
        assert approval["ActionTypeId"]["Category"] == "Approval"


def test_staging_variant_terminates_staging_before_production():
    with_staging, _ = both_variants()
    n = names(with_staging)
    assert n.index("StagingTermination") < n.index("ProductionReadiness")


def test_pipeline_never_terminates_production():
    for p in both_variants() + [committed()]:
        for stage in p["Stages"]:
            for action in stage["Actions"]:
                env_vars = str(action.get("Configuration", {}).get("EnvironmentVariables", ""))
                assert "production-destroy" not in env_vars
                assert not ('"production"' in env_vars and "destroy" in env_vars)


def test_v2_pipeline_does_not_start_on_push():
    for p in both_variants():
        assert p["PipelineType"] == "V2"
        assert p["Stages"][0]["Actions"][0]["Configuration"]["DetectChanges"] is False


def test_same_source_artifact_for_every_stage():
    for p in both_variants():
        for stage in p["Stages"][1:]:
            for action in stage["Actions"]:
                if action["ActionTypeId"]["Category"] == "Build":
                    assert action["InputArtifacts"] == [{"Name": "SourceArtifact"}]


def test_manual_approval_immediately_before_every_production_deploy():
    for p in both_variants() + [committed()]:
        stages = p["Stages"]
        for i, stage in enumerate(stages):
            for action in stage["Actions"]:
                env_vars = str(action.get("Configuration", {}).get("EnvironmentVariables", ""))
                if '"production"' in env_vars and '"deploy"' in env_vars:
                    prev = stages[i - 1]
                    assert prev["Name"] == "ProductionDeploymentApproval"
                    assert [a["ActionTypeId"]["Category"] for a in prev["Actions"]] == ["Approval"]
                    assert prev["Actions"][0]["ActionTypeId"]["Provider"] == "Manual"
