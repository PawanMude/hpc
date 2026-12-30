"""The production deploy step refuses to run unless a person approved it in the same pipeline run."""
import json

import pytest

from helpers import ROOT, load_cfn
from hpcdeploy import pipeline

EXEC = "11111111-2222-3333-4444-555555555555"


class FakeCodePipeline:
    def __init__(self, details, page_size=None):
        self.details, self.page_size, self.calls = details, page_size, []

    def list_action_executions(self, **kw):
        self.calls.append(kw)
        assert kw["pipelineName"] == "aws-hpc-deploy-pipeline"
        rows = [d for d in self.details if d["pipelineExecutionId"] == kw["filter"]["pipelineExecutionId"]]
        if not self.page_size:
            return {"actionExecutionDetails": rows}
        start = int(kw.get("nextToken", 0))
        page = rows[start:start + self.page_size]
        out = {"actionExecutionDetails": page}
        if start + self.page_size < len(rows):
            out["nextToken"] = str(start + self.page_size)
        return out


def action(stage, name, status, execution=EXEC, **extra):
    return {"pipelineExecutionId": execution, "stageName": stage, "actionName": name, "status": status, **extra}


def approval(status, execution=EXEC):
    return action("ProductionDeploymentApproval", "ManualApproval", status, execution,
                  updatedBy="arn:aws:sts::123456789012:assumed-role/Admin/pawan",
                  output={"executionResult": {"externalExecutionSummary": "looks good"}},
                  lastUpdateTime="2026-12-30T05:00:00Z")


@pytest.fixture(autouse=True)
def tmp_root(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    return tmp_path


def record(tmp_root):
    return json.loads((tmp_root / "reports" / "production-approval.json").read_text())


def test_approved_in_this_execution_passes(tmp_root):
    cp = FakeCodePipeline([action("Source", "GitHub", "Succeeded"), approval("Succeeded")])
    assert pipeline.verify_production_approval(cp, EXEC) == 0
    rec = record(tmp_root)
    assert rec["approved"] is True
    assert rec["approval"]["approved_by"].endswith("/pawan")
    assert rec["approval"]["comment"] == "looks good"


@pytest.mark.parametrize("details", [
    [],                                                        # approval stage never reached
    [approval("InProgress")],                                  # still waiting for a person
    [approval("Failed")],                                      # rejected
    [approval("Succeeded", execution="other-execution")],     # approved in a different run
    [action("ProductionDeploymentApproval", "SomethingElse", "Succeeded")],
])
def test_missing_rejected_or_foreign_approval_blocks(tmp_root, details):
    assert pipeline.verify_production_approval(FakeCodePipeline(details), EXEC) == 7
    assert record(tmp_root)["approved"] is False


@pytest.mark.parametrize("execution_id", ["", "local"])
def test_runs_outside_the_pipeline_are_blocked_without_calling_aws(tmp_root, execution_id):
    cp = FakeCodePipeline([approval("Succeeded")])
    assert pipeline.verify_production_approval(cp, execution_id) == 7
    assert cp.calls == []


def test_all_pages_are_read(tmp_root):
    rows = [action("Source", "GitHub", "Succeeded")] * 5 + [approval("Succeeded")]
    cp = FakeCodePipeline(rows, page_size=2)
    assert pipeline.verify_production_approval(cp, EXEC) == 0
    assert len(cp.calls) == 3


def test_production_deploy_step_checks_approval_before_creating_anything():
    text = (ROOT / "scripts/pipeline/run-step.sh").read_text()
    deploy = text[text.index("  deploy)"):text.index(";;", text.index("  deploy)"))]
    assert deploy.index("verify-production-approval") < deploy.index("01-prerequisites.sh")
    assert '"$ENVIRONMENT" == "production"' in deploy


def test_deploy_role_can_only_read_deploy_pipeline_action_history():
    res = load_cfn("infrastructure/iam/control-plane-iam.yaml")["Resources"]["DeployRole"]["Properties"]
    stmts = [s for pol in res["Policies"] for s in pol["PolicyDocument"]["Statement"]]
    cp = [s for s in stmts if any(str(a).startswith("codepipeline:") for a in
                                  (s.get("Action", []) if isinstance(s.get("Action", []), list) else [s["Action"]]))]
    assert len(cp) == 1
    assert cp[0]["Action"] == "codepipeline:ListActionExecutions"
    assert "aws-hpc-deploy-pipeline" in str(cp[0]["Resource"])
