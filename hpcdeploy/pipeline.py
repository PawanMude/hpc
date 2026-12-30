"""Pipeline-only steps: teardown readiness, the hand-off to hpc-terminate, production readiness and the
check that production was approved by a person in this same pipeline run.

    python -m hpcdeploy.pipeline <teardown-readiness|trigger-staging-destroy|production-readiness|verify-production-approval>
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import sys
import time
from typing import Any, Dict

from .common import PROJECT, ValidationError, get_logger, sha256_hex, utc_now

ROOT = pathlib.Path(__file__).resolve().parents[1]
log = get_logger("hpcdeploy.pipeline")
STAGING_DESTROY_PIPELINE = "aws-hpc-staging-destroy-pipeline"
DEPLOY_PIPELINE = "aws-hpc-deploy-pipeline"
PRODUCTION_APPROVAL_STAGE = "ProductionDeploymentApproval"
PRODUCTION_APPROVAL_ACTION = "ManualApproval"
TRIGGER_POLL_SECONDS = 30
TRIGGER_MAX_WAIT_SECONDS = 55 * 60   # keep CodeBuild billing small; retry the stage to keep waiting


def _state(env: str) -> pathlib.Path:
    return ROOT / "state" / env


def _read(path: pathlib.Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def teardown_readiness(s3, bucket: str) -> int:
    """Human-readable summary of what hpc-terminate is expected to remove for staging."""
    m = _read(_state("staging") / "manifest.json")
    loc = _read(_state("staging") / "manifest-location.json")
    phases: Dict[str, list] = {}
    for r in m["resources"]:
        phases.setdefault(r["deletion_phase"], []).append(r)
    est = m.get("cost_estimate", {})
    lines = ["# Staging teardown readiness", "",
             f"- Deployment ID: `{m['deployment_id']}`",
             f"- Manifest: `s3://{bucket}/{loc['manifest']}` (sha256 `{loc['sha256']}`)",
             f"- Source commit: `{m['source']['commit_sha']}`",
             f"- Generated: {utc_now()}", "",
             "Approving the next stage starts `aws-hpc-staging-destroy-pipeline` in hpc-terminate. That pipeline runs its own "
             "read-only dry run, needs its own manual approval and the typed confirmation below, and re-checks ownership "
             "before every destructive phase.", "",
             f"    DELETE {PROJECT} {m['deployment_id']}", "",
             "## Resources recorded for deletion (by phase)", ""]
    for phase in ["cluster", "fsx-filesystem", "fsx-stack", "monitoring-stack", "network-stack"]:
        items = phases.get(phase, [])
        lines.append(f"- **{phase}**: {len(items)} resources")
    lines += ["", "## Never deleted", "", "- Manifest registry, evidence, reports, CodePipeline/CodeBuild control plane, GitHub repositories.",
              "", "## Cost if staging is left running", "",
              f"- About ${est.get('hourly_usd', 0):.2f} per hour, ${est.get('monthly_usd', 0):.2f} per month (GPU busy)."]
    out = ROOT / "reports" / "staging-teardown-readiness.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    s3.put_object(Bucket=bucket, Key=f"reports/staging/{m['deployment_id']}/staging-teardown-readiness.md",
                  Body=out.read_bytes(), ContentType="text/markdown")
    print(out.read_text())
    return 0


def trigger_staging_destroy(codepipeline, execution_id: str) -> int:
    """Start (or resume watching) the staging destroy pipeline for this deployment."""
    dep = _read(_state("staging") / "deployment.json")["deployment_id"]
    marker = _state("staging") / "destroy-execution.json"
    if marker.exists():
        destroy_id = _read(marker)["pipeline_execution_id"]
        log.info("resuming watch of %s execution %s", STAGING_DESTROY_PIPELINE, destroy_id)
    else:
        resp = codepipeline.start_pipeline_execution(
            name=STAGING_DESTROY_PIPELINE,
            variables=[{"name": "EXPECTED_DEPLOYMENT_ID", "value": dep},
                       {"name": "REQUESTED_BY", "value": f"aws-hpc-deploy-pipeline/{execution_id}"}],
            clientRequestToken=f"deploy-{execution_id}"[:128],
        )
        destroy_id = resp["pipelineExecutionId"]
        marker.write_text(json.dumps({"pipeline_execution_id": destroy_id, "deployment_id": dep,
                                      "started_at": utc_now()}, indent=2), encoding="utf-8")
        log.info("started %s execution %s for staging deployment %s", STAGING_DESTROY_PIPELINE, destroy_id, dep)
    start = time.time()
    while True:
        status = codepipeline.get_pipeline_execution(
            pipelineName=STAGING_DESTROY_PIPELINE, pipelineExecutionId=destroy_id)["pipelineExecution"]["status"]
        log.info("staging destroy execution %s: %s", destroy_id, status)
        if status == "Succeeded":
            return 0
        if status in ("Failed", "Stopped", "Superseded", "Cancelled"):
            log.error("staging destroy did not succeed (%s); staging may still be running - check hpc-terminate", status)
            return 1
        if time.time() - start > TRIGGER_MAX_WAIT_SECONDS:
            log.error("staging destroy is still %s (waiting for its approval?). Approve it in "
                      "aws-hpc-staging-destroy-pipeline, then retry this stage - it resumes watching the same execution.",
                      status)
            return 5
        time.sleep(TRIGGER_POLL_SECONDS)


def verify_teardown_report(s3, kms, bucket: str, key_arn: str, deployment_id: str) -> Dict[str, Any]:
    base = f"teardown/staging/{deployment_id}"
    body = s3.get_object(Bucket=bucket, Key=f"{base}/teardown-result.json")["Body"].read()
    sig = json.loads(s3.get_object(Bucket=bucket, Key=f"{base}/teardown-result.json.sig.json")["Body"].read())
    digest = sha256_hex(body)
    message = f"{PROJECT}|teardown|staging|{deployment_id}|{digest}".encode()
    if sig.get("message") != message.decode():
        raise ValidationError("teardown report signature message mismatch")
    ok = kms.verify_mac(KeyId=key_arn, Message=message, Mac=base64.b64decode(sig["mac_b64"]),
                        MacAlgorithm="HMAC_SHA_256").get("MacValid")
    if not ok:
        raise ValidationError("teardown report signature invalid")
    return json.loads(body)


def production_readiness_without_staging(commit_sha: str) -> int:
    """Production-only mode (pipeline.staging_enabled: false): no staging to verify."""
    out = ROOT / "reports" / "production-readiness.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("# Production readiness: READY (staging skipped)\n\n"
                   f"- Source commit: `{commit_sha}`\n- Checked: {utc_now()}\n"
                   "- Staging is disabled in config/deployment-config.yaml (pipeline.staging_enabled: false) to reduce "
                   "proof-of-concept cost. This production deployment is the first real deployment of this commit.\n"
                   "- Static validation, security checks and infrastructure tests passed in this pipeline run.\n"
                   "- Review reports/production-cost-estimate.md before approving.\n", encoding="utf-8")
    print(out.read_text())
    return 0


def production_readiness(s3, kms, bucket: str, key_arn: str, commit_sha: str) -> int:
    dep = _read(_state("staging") / "deployment.json")["deployment_id"]
    manifest = _read(_state("staging") / "manifest.json")
    problems = []
    if manifest["source"]["commit_sha"] != commit_sha:
        problems.append(f"staging was validated at {manifest['source']['commit_sha']} but this run is {commit_sha}")
    try:
        report = verify_teardown_report(s3, kms, bucket, key_arn, dep)
        if report.get("deployment_id") != dep or report.get("environment") != "staging":
            problems.append("teardown report is for a different deployment")
        if report.get("verification") != "COMPLETE":
            problems.append(f"staging teardown verification is {report.get('verification')}, not COMPLETE")
        if report.get("remaining_owned_resources"):
            problems.append(f"staging still has owned resources: {report['remaining_owned_resources']}")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"no valid signed staging teardown report: {exc}")
    out = ROOT / "reports" / "production-readiness.md"
    out.parent.mkdir(exist_ok=True)
    status = "READY" if not problems else "NOT READY"
    out.write_text(f"# Production readiness: {status}\n\n- Staging deployment: `{dep}`\n- Source commit: `{commit_sha}`\n"
                   f"- Checked: {utc_now()}\n\n" + ("\n".join(f"- {p}" for p in problems) or "- Staging validated and fully terminated.") + "\n",
                   encoding="utf-8")
    print(out.read_text())
    return 0 if not problems else 6


def verify_production_approval(cp, execution_id: str, pipeline_name: str = DEPLOY_PIPELINE) -> int:
    """Fail closed unless a person approved ProductionDeploymentApproval in this very pipeline execution.

    Guards against the production deploy CodeBuild action being started outside the pipeline, from another
    execution, or after an approval that was rejected or never given.
    """
    out = ROOT / "reports" / "production-approval.json"
    out.parent.mkdir(exist_ok=True)
    problems = []
    approval = None
    if not execution_id or execution_id == "local":
        problems.append("no pipeline execution id: production can only be deployed by aws-hpc-deploy-pipeline")
    else:
        details, token = [], None
        while True:
            kw = {"pipelineName": pipeline_name, "filter": {"pipelineExecutionId": execution_id}}
            if token:
                kw["nextToken"] = token
            page = cp.list_action_executions(**kw)
            details += page.get("actionExecutionDetails", [])
            token = page.get("nextToken")
            if not token:
                break
        matches = [d for d in details if d.get("stageName") == PRODUCTION_APPROVAL_STAGE
                   and d.get("actionName") == PRODUCTION_APPROVAL_ACTION
                   and d.get("pipelineExecutionId") == execution_id]
        approved = [d for d in matches if d.get("status") == "Succeeded"]
        if not matches:
            problems.append(f"no {PRODUCTION_APPROVAL_STAGE} action found in execution {execution_id}")
        elif not approved:
            problems.append(f"{PRODUCTION_APPROVAL_STAGE} is {matches[-1].get('status')}, not approved")
        else:
            d = approved[-1]
            approval = {"approved_by": d.get("updatedBy", "unknown"),
                        "comment": ((d.get("output") or {}).get("executionResult") or {}).get("externalExecutionSummary", ""),
                        "approved_at": str(d.get("lastUpdateTime", ""))}
    record = {"pipeline": pipeline_name, "pipeline_execution_id": execution_id, "checked_at": utc_now(),
              "approved": not problems, "approval": approval, "problems": problems}
    out.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    if problems:
        for p in problems:
            log.error("production deployment blocked: %s", p)
        return 7
    log.info("production approved by %s in execution %s", approval["approved_by"], execution_id)
    return 0


def main(argv=None) -> int:
    import os  # pylint: disable=import-outside-toplevel
    from . import aws  # pylint: disable=import-outside-toplevel
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["teardown-readiness", "trigger-staging-destroy", "production-readiness",
                                     "verify-production-approval"])
    args = ap.parse_args(argv)
    if args.step == "verify-production-approval":
        return verify_production_approval(aws.client("codepipeline"), os.environ.get("PIPELINE_EXECUTION_ID", ""))
    bucket = os.environ["REGISTRY_BUCKET"]
    if args.step == "teardown-readiness":
        return teardown_readiness(aws.client("s3"), bucket)
    if args.step == "trigger-staging-destroy":
        return trigger_staging_destroy(aws.client("codepipeline"), os.environ["PIPELINE_EXECUTION_ID"])
    from .config import staging_enabled  # pylint: disable=import-outside-toplevel
    if not staging_enabled():
        return production_readiness_without_staging(os.environ.get("SOURCE_COMMIT_SHA", "unknown"))
    return production_readiness(aws.client("s3"), aws.client("kms"), bucket, os.environ["TEARDOWN_SIGNING_KEY_ARN"],
                                os.environ["SOURCE_COMMIT_SHA"])


if __name__ == "__main__":
    sys.exit(main())
