import subprocess
import sys

from helpers import ROOT, load_cfn

EXPECTED_ORDER = [
    "Source", "StaticValidation", "SecurityChecks", "InfrastructureTests", "StagingDeployment",
    "ClusterValidation", "SlurmWorkload", "FsxValidation", "GpuValidation", "EvidenceCollection",
    "CostReport", "StagingTeardownReadiness", "StagingTerminationApproval", "StagingTermination",
    "ProductionReadiness", "ProductionDeploymentApproval", "ProductionDeployment", "ProductionValidation",
    "FinalDeploymentEvidence",
]


def pipeline():
    return load_cfn("infrastructure/codepipeline/deploy-pipeline.yaml")["Resources"]["DeployPipeline"]["Properties"]


def test_generator_and_template_in_sync():
    r = subprocess.run([sys.executable, str(ROOT / "scripts/lib/gen_pipeline.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_nineteen_stages_in_required_order():
    assert [s["Name"] for s in pipeline()["Stages"]] == EXPECTED_ORDER


def test_production_only_after_staging_termination_and_manual_approval():
    names = [s["Name"] for s in pipeline()["Stages"]]
    assert names.index("StagingTermination") < names.index("ProductionReadiness") < names.index("ProductionDeploymentApproval") < names.index("ProductionDeployment")
    approval = pipeline()["Stages"][names.index("ProductionDeploymentApproval")]["Actions"][0]
    assert approval["ActionTypeId"]["Category"] == "Approval"


def test_pipeline_never_terminates_production():
    for stage in pipeline()["Stages"]:
        for action in stage["Actions"]:
            env_vars = action.get("Configuration", {}).get("EnvironmentVariables", "")
            assert "production-destroy" not in env_vars
            assert not ('"production"' in env_vars and "destroy" in env_vars)


def test_v2_pipeline_does_not_start_on_push():
    p = pipeline()
    assert p["PipelineType"] == "V2"
    assert p["Stages"][0]["Actions"][0]["Configuration"]["DetectChanges"] is False


def test_same_source_artifact_for_every_stage():
    for stage in pipeline()["Stages"][1:]:
        for action in stage["Actions"]:
            if action["ActionTypeId"]["Category"] == "Build":
                assert action["InputArtifacts"] == [{"Name": "SourceArtifact"}]
