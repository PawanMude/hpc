import json

from hpcdeploy import cli


def test_new_deployment_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["new-deployment", "--env", "staging"]) == 0
    first = json.loads((tmp_path / "state/staging/deployment.json").read_text())
    assert cli.main(["new-deployment", "--env", "staging"]) == 0
    second = json.loads((tmp_path / "state/staging/deployment.json").read_text())
    assert first == second
    assert first["tags"]["DeploymentId"] == first["deployment_id"]


def test_staging_and_production_get_independent_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    cli.main(["new-deployment", "--env", "staging"])
    cli.main(["new-deployment", "--env", "production"])
    s = json.loads((tmp_path / "state/staging/deployment.json").read_text())
    p = json.loads((tmp_path / "state/production/deployment.json").read_text())
    assert s["deployment_id"] != p["deployment_id"]
    assert s["name_prefix"].startswith("hpc-stg-") and p["name_prefix"].startswith("hpc-prd-")


def test_cost_report_offline_writes_required_files(tmp_path, monkeypatch, root):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    (tmp_path / "config").symlink_to(root / "config")
    assert cli.main(["cost-report"]) == 0
    for name in ("staging-cost-estimate.md", "production-cost-estimate.md", "combined-cost-estimate.md"):
        assert (tmp_path / "reports" / name).exists()
