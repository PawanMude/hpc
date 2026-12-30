import json

import pytest

from hpcdeploy import config, cost

TYPES = ["t8i.medium", "g4dn.xlarge"]


@pytest.fixture
def rates():
    return cost.get_rates(TYPES)


def test_snapshot_is_dated_and_sourced(rates):
    assert rates["retrieved_at"].startswith("2026-")
    assert "snapshot" in rates["source"]
    assert all(s["url"].startswith("https://pricing.us-east-1.amazonaws.com/") for s in rates["sources"].values())


def test_fsx_storage_billed_for_full_provisioned_capacity(rates):
    cfg = config.load("staging")
    est = cost.estimate_environment(cfg, rates)
    expected = 1200 * rates["rates"]["fsx_lustre_scratch_ssd_per_gb_month"] / 730
    assert est["per_resource_hourly"]["FSx for Lustre SCRATCH_2 storage"] == pytest.approx(expected, rel=1e-4)


def test_cluster_termination_does_not_stop_fsx_billing(rates):
    est = cost.estimate_environment(config.load("staging"), rates)
    fsx_only = est["fsx_only_after_cluster_termination_hourly_usd"]
    assert fsx_only > 0
    assert fsx_only < est["gpu_scaled_to_zero_hourly_usd"] < est["hourly_usd"]


def test_hourly_total_is_sum_of_resources(rates):
    est = cost.estimate_environment(config.load("production"), rates)
    assert est["hourly_usd"] == pytest.approx(sum(est["per_resource_hourly"].values()))
    assert est["monthly_usd"] == pytest.approx(est["hourly_usd"] * 730)


def test_budget_gate_blocks_and_explicit_approval_overrides(rates):
    cfg = config.load("staging")
    est = cost.estimate_environment(cfg, rates)
    cfg["env"]["budget"]["max_estimated_usd"] = 0.5
    ok, msg = cost.budget_gate(est, cfg, approved=False)
    assert not ok and "BLOCKED" in msg
    ok, msg = cost.budget_gate(est, cfg, approved=True)
    assert ok and "EXPLICITLY APPROVED" in msg


def test_reports_cover_all_runtimes(rates):
    cfgs = {e: config.load(e) for e in ("staging", "production")}
    ests = {e: cost.estimate_environment(c, rates) for e, c in cfgs.items()}
    text = cost.environment_report(ests["staging"], cfgs["staging"])
    for label, _ in cost.RUNTIMES:
        assert f"| {label} |" in text
    assert "leaves it in place" in text
    combined = cost.combined_report(ests["staging"], ests["production"], cost.control_plane_monthly(rates))
    assert "Control plane" in combined and "both together" in combined.lower()


class FakePricing:
    """Mimics pricing.get_products responses (PriceList entries are JSON strings)."""

    def __init__(self, price_by_usagetype, ec2):
        self.p, self.ec2 = price_by_usagetype, ec2
        self.calls = []

    def get_products(self, ServiceCode, Filters, MaxResults):  # noqa: N803 - boto3 names
        self.calls.append((ServiceCode, Filters))
        f = {x["Field"]: x["Value"] for x in Filters}
        price = self.ec2.get(f["instanceType"]) if "instanceType" in f else self.p.get(f.get("usagetype"))
        if price is None:
            return {"PriceList": []}
        item = {"terms": {"OnDemand": {"x": {"priceDimensions": {"y": {"beginRange": "0", "pricePerUnit": {"USD": str(price)}}}}}}}
        return {"PriceList": [json.dumps(item)]}


def test_live_rates_parsed_from_price_list_api():
    snap = cost.load_snapshot()["rates"]
    by_usage = {"EBS:VolumeUsage.gp3": 0.08, "USE1-Storage": 0.14, "USE1-Storage.SSD.125": 0.145,
                "NatGateway-Hours": 0.045, "NatGateway-Bytes": 0.045, "USE1-PublicIPv4:InUseAddress": 0.005,
                "USE1-actionExecutionMinute": 0.002, "USE1-Build-Min:Linux:g1.small": 0.005,
                "USE1-DataProcessing-Bytes": 0.5, "USE1-TimedStorage-ByteHrs": 0.03, "CW:AlarmMonitorUsage": 0.1,
                "TimedStorage-ByteHrs": 0.023, "Requests-Tier1": 0.000005, "us-east-1-KMS-Keys": 1.0}
    fake = FakePricing(by_usage, {"t8i.medium": 0.04992, "g4dn.xlarge": 0.526})
    rates = cost.get_rates(TYPES, pricing_client=fake, allow_snapshot=False)
    assert rates["source"].endswith("(live)")
    assert rates["rates"]["ec2_ondemand_linux_per_hour"]["g4dn.xlarge"] == 0.526
    assert rates["rates"]["s3_put_per_1000"] == pytest.approx(snap["s3_put_per_1000"])
    assert any(c[0] == "AmazonFSx" for c in fake.calls)


def test_live_failure_falls_back_to_snapshot():
    fake = FakePricing({}, {})
    rates = cost.get_rates(TYPES, pricing_client=fake, allow_snapshot=True)
    assert "snapshot" in rates["source"]
    with pytest.raises(LookupError):
        cost.get_rates(TYPES, pricing_client=fake, allow_snapshot=False)


def test_skipping_staging_lowers_demo_cost(rates):
    cfgs = {e: config.load(e) for e in ("staging", "production")}
    ests = {e: cost.estimate_environment(c, rates) for e, c in cfgs.items()}
    full = sum(cost.control_plane_monthly(rates, staging_enabled=True).values())
    lean = sum(cost.control_plane_monthly(rates, staging_enabled=False).values())
    assert lean < full
    with_stg = cost.demo_cost(ests["staging"], ests["production"], full, True)
    without = cost.demo_cost(ests["staging"], ests["production"], lean, False)
    assert without["staging"] == 0
    assert without["production"] == with_stg["production"]
    assert without["total"] < with_stg["total"]
    report = cost.combined_report(ests["staging"], ests["production"],
                                  cost.control_plane_monthly(rates, staging_enabled=False), staging_enabled=False,
                                  control_other_mode=cost.control_plane_monthly(rates, staging_enabled=True))
    assert "production only (staging disabled)" in report
    assert f"**${with_stg['total']:,.2f}**" in report and f"**${without['total']:,.2f}**" in report
