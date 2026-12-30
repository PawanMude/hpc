"""Cost estimation, reports and the pre-deployment budget gate.

Rates come from the AWS Price List API (boto3 `pricing`, endpoint us-east-1) at run time.
If the API is unreachable (CI, offline), the dated snapshot in pricing/ is used and every
report says so. No rate is hardcoded in this module.
"""
from __future__ import annotations

import copy
import json
import pathlib
from typing import Any, Dict, List, Optional, Tuple

from .common import REGION, get_logger, utc_now

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "pricing" / "us-east-1-price-snapshot.json"
HOURS_PER_MONTH = 730.0
RUNTIMES: List[Tuple[str, float]] = [("1 hour", 1), ("2 hours", 2), ("4 hours", 4), ("8 hours", 8),
                                     ("24 hours", 24), ("7 days", 168), ("30 days", 720)]
LOCATION = "US East (N. Virginia)"
log = get_logger("hpcdeploy.cost")


# ------------------------------------------------------------------ price lookup
def _first_usd(price_item: str, begin_range: str = "0") -> Optional[float]:
    item = json.loads(price_item)
    for term in item.get("terms", {}).get("OnDemand", {}).values():
        for dim in term.get("priceDimensions", {}).values():
            if dim.get("beginRange", "0") == begin_range:
                return float(dim["pricePerUnit"]["USD"])
    return None


def _query(pricing, service: str, filters: Dict[str, str], begin_range: str = "0") -> Optional[float]:
    resp = pricing.get_products(
        ServiceCode=service,
        Filters=[{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()],
        MaxResults=10,
    )
    prices = [p for p in (_first_usd(i, begin_range) for i in resp.get("PriceList", [])) if p is not None]
    if not prices:
        return None
    if len(set(prices)) > 1:
        log.warning("multiple prices for %s %s: %s - using the highest", service, filters, prices)
    return max(prices)


def fetch_live_rates(pricing, instance_types: List[str]) -> Dict[str, Any]:
    """Return rates in the same shape as the snapshot, or raise on any lookup failure."""
    ec2 = {}
    for it in instance_types:
        price = _query(pricing, "AmazonEC2", {
            "instanceType": it, "regionCode": REGION, "operatingSystem": "Linux", "tenancy": "Shared",
            "preInstalledSw": "NA", "capacitystatus": "Used", "licenseModel": "No License required"})
        if price is None:
            raise LookupError(f"no on-demand Linux price for {it}")
        ec2[it] = price
    lookups = {
        "ebs_gp3_per_gb_month": ("AmazonEC2", {"usagetype": "EBS:VolumeUsage.gp3", "regionCode": REGION}),
        "fsx_lustre_scratch_ssd_per_gb_month": ("AmazonFSx", {"usagetype": "USE1-Storage", "fileSystemType": "Lustre",
                                                               "deploymentOption": "Single-AZ", "storageType": "SSD"}),
        "fsx_lustre_persistent2_125_per_gb_month": ("AmazonFSx", {"usagetype": "USE1-Storage.SSD.125"}),
        "nat_gateway_per_hour": ("AmazonEC2", {"usagetype": "NatGateway-Hours", "regionCode": REGION}),
        "nat_gateway_per_gb_processed": ("AmazonEC2", {"usagetype": "NatGateway-Bytes", "regionCode": REGION}),
        "public_ipv4_per_hour": ("AmazonVPC", {"usagetype": "USE1-PublicIPv4:InUseAddress"}),
        "codepipeline_v2_per_action_minute": ("AWSCodePipeline", {"usagetype": "USE1-actionExecutionMinute"}),
        "codebuild_general1_small_per_minute": ("CodeBuild", {"usagetype": "USE1-Build-Min:Linux:g1.small"}),
        "cloudwatch_logs_ingest_per_gb": ("AmazonCloudWatch", {"usagetype": "USE1-DataProcessing-Bytes"}),
        "cloudwatch_logs_storage_per_gb_month": ("AmazonCloudWatch", {"usagetype": "USE1-TimedStorage-ByteHrs"}),
        "cloudwatch_alarm_per_month": ("AmazonCloudWatch", {"usagetype": "CW:AlarmMonitorUsage", "regionCode": REGION}),
        "s3_standard_per_gb_month": ("AmazonS3", {"usagetype": "TimedStorage-ByteHrs", "regionCode": REGION}),
        "s3_put_per_1000": ("AmazonS3", {"usagetype": "Requests-Tier1", "regionCode": REGION}),
        "kms_customer_managed_key_per_month": ("awskms", {"usagetype": "us-east-1-KMS-Keys"}),
    }
    rates: Dict[str, Any] = {"ec2_ondemand_linux_per_hour": ec2,
                             "codepipeline_v2_free_action_minutes_per_month": 100}
    for key, (service, flt) in lookups.items():
        price = _query(pricing, service, flt)
        if price is None:
            raise LookupError(f"no price for {key}")
        rates[key] = price
    rates["s3_put_per_1000"] = rates["s3_put_per_1000"] * 1000  # API returns per request
    return {"region": REGION, "retrieved_at": utc_now(), "currency": "USD",
            "sources": {"AWS Price List Query API": {"url": "https://api.pricing.us-east-1.amazonaws.com"}},
            "rates": rates, "source": "AWS Price List Query API (live)"}


def load_snapshot(path: pathlib.Path = SNAPSHOT) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    data["source"] = f"Price List bulk offer files snapshot ({data['retrieved_at']})"
    return data


def get_rates(instance_types: List[str], pricing_client=None, allow_snapshot: bool = True) -> Dict[str, Any]:
    if pricing_client is not None:
        try:
            return fetch_live_rates(pricing_client, instance_types)
        except Exception as exc:  # noqa: BLE001 - any failure falls back, loudly
            if not allow_snapshot:
                raise
            log.warning("live pricing failed (%s); using dated snapshot", exc)
    snap = load_snapshot()
    missing = [it for it in instance_types if it not in snap["rates"]["ec2_ondemand_linux_per_hour"]]
    if missing:
        raise LookupError(f"snapshot has no price for {missing}")
    return snap


# ------------------------------------------------------------------ model
def environment_hourly(rates: Dict[str, Any], *, head_type: str, gpu_type: str, fsx_gib: int,
                       root_gib: int, nat: bool, nat_gb_per_day: float, log_gb_per_day: float,
                       gpu_running: bool = True, cluster_running: bool = True,
                       network_present: bool = True, fsx_present: bool = True) -> Dict[str, float]:
    """Per-resource hourly cost (USD) for one environment."""
    r = rates["rates"]
    ec2 = r["ec2_ondemand_linux_per_hour"]
    gb_month_to_hour = 1.0 / HOURS_PER_MONTH
    items = {
        "FSx for Lustre SCRATCH_2 storage": fsx_gib * r["fsx_lustre_scratch_ssd_per_gb_month"] * gb_month_to_hour if fsx_present else 0.0,
        f"Head node EC2 ({head_type})": ec2[head_type] if cluster_running else 0.0,
        f"GPU compute EC2 ({gpu_type})": ec2[gpu_type] if (cluster_running and gpu_running) else 0.0,
        "EBS gp3 root volumes": root_gib * ((1 if cluster_running else 0) + (1 if cluster_running and gpu_running else 0))
                                * r["ebs_gp3_per_gb_month"] * gb_month_to_hour,
        "NAT Gateway hours": r["nat_gateway_per_hour"] if (nat and network_present) else 0.0,
        "NAT Gateway data processing": (nat_gb_per_day / 24.0) * r["nat_gateway_per_gb_processed"]
                                       if (nat and network_present and cluster_running) else 0.0,
        "Public IPv4 addresses": r["public_ipv4_per_hour"] * ((1 if cluster_running else 0) + (1 if nat and network_present else 0)),
        "CloudWatch Logs ingestion": (log_gb_per_day / 24.0) * r["cloudwatch_logs_ingest_per_gb"] if cluster_running else 0.0,
        "CloudWatch alarm (FSx capacity)": r["cloudwatch_alarm_per_month"] * gb_month_to_hour if fsx_present else 0.0,
    }
    return {k: round(v, 6) for k, v in items.items()}


def control_plane_monthly(rates: Dict[str, Any], runs_per_month: int = 1, staging_enabled: bool = True) -> Dict[str, float]:
    """Shared CI/CD control plane, billed once for both environments."""
    r = rates["rates"]
    # 19-stage flow incl. the staging destroy run ~270 build minutes; production-only flow ~150.
    codebuild_minutes_per_run = 270 if staging_enabled else 150
    action_minutes_per_run = codebuild_minutes_per_run   # manual approvals are not billed
    billable_action_minutes = max(0, action_minutes_per_run * runs_per_month - r["codepipeline_v2_free_action_minutes_per_month"])
    return {
        "KMS keys (registry encryption, manifest HMAC, teardown HMAC)": 3 * r["kms_customer_managed_key_per_month"],
        "S3 registry + artifacts (~2 GB, ~2,000 PUTs)": 2 * r["s3_standard_per_gb_month"] + 2 * r["s3_put_per_1000"],
        "CodeBuild general1.small minutes": codebuild_minutes_per_run * runs_per_month * r["codebuild_general1_small_per_minute"],
        "CodePipeline V2 action minutes": billable_action_minutes * r["codepipeline_v2_per_action_minute"],
    }


def _settings(cfg: Dict[str, Any], head_type: Optional[str], gpu_type: Optional[str]) -> Dict[str, Any]:
    return {
        "head_type": head_type or cfg["head_node"]["instance_type"],
        "gpu_type": gpu_type or cfg["gpu"]["preferred_instance_type"],
        "fsx_gib": int(cfg["fsx"]["storage_capacity_gib"]),
        "root_gib": int(cfg["cost"].get("root_volume_gib", 40)),
        "nat": bool(cfg["env"].get("enable_nat_gateway", True)),
        "nat_gb_per_day": float(cfg["cost"].get("assumed_nat_gb_per_day", 2)),
        "log_gb_per_day": float(cfg["cost"].get("assumed_log_gb_per_day", 0.2)),
    }


def estimate_environment(cfg: Dict[str, Any], rates: Dict[str, Any], head_type: str = None,
                         gpu_type: str = None) -> Dict[str, Any]:
    s = _settings(cfg, head_type, gpu_type)
    full = environment_hourly(rates, **s)
    scaled_to_zero = environment_hourly(rates, **s, gpu_running=False)
    fsx_only = environment_hourly(rates, **s, cluster_running=False, gpu_running=False, network_present=False)
    fsx_and_network = environment_hourly(rates, **s, cluster_running=False, gpu_running=False)
    total = sum(full.values())
    return {
        "environment": cfg["env"]["environment"],
        "settings": s,
        "per_resource_hourly": full,
        "hourly_usd": total,
        "daily_usd": total * 24,
        "monthly_usd": total * HOURS_PER_MONTH,
        "gpu_scaled_to_zero_hourly_usd": sum(scaled_to_zero.values()),
        "fsx_only_after_cluster_termination_hourly_usd": sum(fsx_only.values()),
        "fsx_and_network_after_cluster_termination_hourly_usd": sum(fsx_and_network.values()),
        "pricing_source": rates["source"],
        "pricing_retrieved_at": rates["retrieved_at"],
    }


def runtime_cost(hourly: float, hours: float) -> float:
    return round(hourly * hours, 2)


# ------------------------------------------------------------------ gate
def budget_gate(estimate: Dict[str, Any], cfg: Dict[str, Any], approved: bool) -> Tuple[bool, str]:
    b = cfg["env"]["budget"]
    hours = float(b["planned_runtime_hours"])
    limit = float(b["max_estimated_usd"])
    planned = runtime_cost(estimate["hourly_usd"], hours)
    if planned <= limit:
        return True, f"PASS: estimated ${planned:.2f} for {hours:g} h is within the ${limit:.2f} limit"
    if approved:
        return True, (f"PASS (EXPLICITLY APPROVED): estimated ${planned:.2f} for {hours:g} h exceeds the "
                      f"${limit:.2f} limit; BUDGET_APPROVED=true was supplied by a human")
    return False, (f"BLOCKED: estimated ${planned:.2f} for {hours:g} h exceeds the ${limit:.2f} limit. "
                   "Lower the planned runtime or start the pipeline with BUDGET_APPROVED=true after approval.")


# ------------------------------------------------------------------ reports
def _money(v: float) -> str:
    return f"${v:,.2f}" if v >= 0.01 or v == 0 else f"${v:,.4f}"


def _hourly(v: float) -> str:
    return f"${v:,.4f}"


def environment_report(est: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    env = est["environment"]
    lines = [f"# {env.capitalize()} cost estimate", "",
             f"- Region: {REGION}",
             f"- Pricing source: {est['pricing_source']}",
             f"- Pricing retrieved: {est['pricing_retrieved_at']}",
             f"- Generated: {utc_now()}",
             "- On-demand Linux rates, USD, excluding tax, credits and Savings Plans.",
             "", "## Cost per resource", "",
             "| Resource | Hourly | Daily | Monthly (730 h) |", "|---|---:|---:|---:|"]
    for name, h in est["per_resource_hourly"].items():
        lines.append(f"| {name} | {_hourly(h)} | {_money(h * 24)} | {_money(h * HOURS_PER_MONTH)} |")
    lines.append(f"| **Total (cluster running, GPU busy)** | **{_hourly(est['hourly_usd'])}** | "
                 f"**{_money(est['daily_usd'])}** | **{_money(est['monthly_usd'])}** |")
    lines += ["", "## Runtime scenarios", "",
              "| Runtime | GPU busy the whole time | GPU scaled to zero (head + FSx + network) | FSx left after cluster deleted (FSx only) |",
              "|---|---:|---:|---:|"]
    for label, hours in RUNTIMES:
        lines.append(f"| {label} | {_money(runtime_cost(est['hourly_usd'], hours))} | "
                     f"{_money(runtime_cost(est['gpu_scaled_to_zero_hourly_usd'], hours))} | "
                     f"{_money(runtime_cost(est['fsx_only_after_cluster_termination_hourly_usd'], hours))} |")
    fsx_h = est["fsx_only_after_cluster_termination_hourly_usd"]
    lines += ["", "## FSx for Lustre keeps billing after the cluster is deleted", "",
              "The file system is created by its own CloudFormation stack, not by ParallelCluster. "
              "Deleting the cluster with ParallelCluster leaves it in place. Until hpc-terminate removes it, it bills for the full "
              f"{est['settings']['fsx_gib']:,} GiB of provisioned capacity: {_money(fsx_h)} per hour, "
              f"{_money(fsx_h * 24)} per day, {_money(fsx_h * HOURS_PER_MONTH)} per month. "
              f"With the network still present (NAT Gateway and its address) it is "
              f"{_money(est['fsx_and_network_after_cluster_termination_hourly_usd'] * HOURS_PER_MONTH)} per month.",
              "", "## Savings from complete termination", "",
              f"Terminating everything stops {_money(est['hourly_usd'])} per hour while the GPU is busy, or "
              f"{_money(est['gpu_scaled_to_zero_hourly_usd'])} per hour when it has scaled to zero. Over 30 days that avoids "
              f"{_money(est['gpu_scaled_to_zero_hourly_usd'] * 720)} (idle GPU) to {_money(est['hourly_usd'] * 720)} (busy GPU).",
              "", "## Budget gate", "",
              f"- Planned runtime: {cfg['env']['budget']['planned_runtime_hours']} h",
              f"- Limit: {_money(float(cfg['env']['budget']['max_estimated_usd']))}",
              f"- Monthly AWS Budgets alert: {_money(float(cfg['env']['budget']['monthly_budget_usd']))}",
              "", "## Assumptions and cost risks", "",
              f"- Root volumes are {est['settings']['root_gib']} GiB gp3 (ParallelCluster AMI default); the real size is recorded in actual-resource-inventory.md.",
              f"- NAT data processing assumes {est['settings']['nat_gb_per_day']} GB/day; S3 traffic uses the free gateway endpoint instead.",
              f"- CloudWatch Logs ingestion assumes {est['settings']['log_gb_per_day']} GB/day.",
              "- Public IPv4: head node address plus the NAT Gateway Elastic IP.",
              "- Not included: data transfer out to the internet and the DynamoDB table created by ParallelCluster (small; managed DNS is disabled, so no Route 53 hosted zone), "
              "AWS Budgets (first two budgets free), and any Spot or Savings Plans discounts.",
              "- Risks: the GPU node not scaling down (check ScaledownIdletime), forgetting to delete FSx, NAT data spikes, "
              "repeated pipeline runs, and log retention growth.",
              "- SCRATCH_2 is billed for provisioned capacity whether or not it is used."]
    return "\n".join(lines) + "\n"


def demo_cost(stg: Dict[str, Any], prd: Dict[str, Any], ctrl_month: float, staging_enabled: bool,
              staging_hours: float = 4, production_hours: float = 24, busy_gpu_hours: float = 2) -> Dict[str, float]:
    """Typical demonstration: optional staging run, then production with a short busy-GPU window."""
    gpu_extra = prd["hourly_usd"] - prd["gpu_scaled_to_zero_hourly_usd"]
    staging = runtime_cost(stg["hourly_usd"], staging_hours) if staging_enabled else 0.0
    production = runtime_cost(prd["gpu_scaled_to_zero_hourly_usd"], production_hours) + runtime_cost(gpu_extra, busy_gpu_hours)
    return {"staging": staging, "production": production, "control_plane": round(ctrl_month, 2),
            "total": round(staging + production + ctrl_month, 2)}


def combined_report(stg: Dict[str, Any], prd: Dict[str, Any], control: Dict[str, float],
                    staging_enabled: bool = True, control_other_mode: Dict[str, float] = None) -> str:
    ctrl_month = sum(control.values())
    other_month = sum((control_other_mode or control).values())
    ctrl_with_staging = ctrl_month if staging_enabled else other_month
    ctrl_without_staging = other_month if staging_enabled else ctrl_month
    lines = ["# Combined cost estimate (staging + production + control plane)", "",
             f"- Pricing source: {stg['pricing_source']} (retrieved {stg['pricing_retrieved_at']})",
             f"- Generated: {utc_now()}", "",
             "## Per environment", "",
             "| | Hourly | Daily | Monthly |", "|---|---:|---:|---:|"]
    for est in (stg, prd):
        lines.append(f"| {est['environment']} | {_hourly(est['hourly_usd'])} | {_money(est['daily_usd'])} | {_money(est['monthly_usd'])} |")
    both_h = stg["hourly_usd"] + prd["hourly_usd"]
    lines.append(f"| both at once | {_hourly(both_h)} | {_money(both_h * 24)} | {_money(both_h * HOURS_PER_MONTH)} |")
    lines += ["", "## Control plane (shared, always on)", "", "| Item | Monthly |", "|---|---:|"]
    for k, v in control.items():
        lines.append(f"| {k} | {_money(v)} |")
    lines.append(f"| **Total** | **{_money(ctrl_month)}** |")
    lines += ["", "## Runtime scenarios", "",
              "The intended lifecycle never runs both environments together: staging is terminated before production is deployed.", "",
              "| Runtime | Staging only | Production only | Both together | Production, GPU scaled to zero |",
              "|---|---:|---:|---:|---:|"]
    for label, hours in RUNTIMES:
        lines.append(f"| {label} | {_money(runtime_cost(stg['hourly_usd'], hours))} | {_money(runtime_cost(prd['hourly_usd'], hours))} | "
                     f"{_money(runtime_cost(both_h, hours))} | {_money(runtime_cost(prd['gpu_scaled_to_zero_hourly_usd'], hours))} |")
    with_stg = demo_cost(stg, prd, ctrl_with_staging, True)
    without = demo_cost(stg, prd, ctrl_without_staging, False)
    mode = "production only (staging disabled)" if not staging_enabled else "staging then production"
    lines += ["", "## Typical proof-of-concept run", "",
              f"Current pipeline mode: **{mode}** (config/deployment-config.yaml `pipeline.staging_enabled`).", "",
              "| | With staging (4 h) | Production only |", "|---|---:|---:|",
              f"| Staging, 4 hours, GPU busy | {_money(with_stg['staging'])} | {_money(0)} |",
              f"| Production, 24 hours, GPU busy for 2 | {_money(with_stg['production'])} | {_money(without['production'])} |",
              f"| Control plane, one month | {_money(with_stg['control_plane'])} | {_money(without['control_plane'])} |",
              f"| **Total** | **{_money(with_stg['total'])}** | **{_money(without['total'])}** |", "",
              "The control plane costs less without staging because each run uses about 150 build minutes instead of 270. "
              "The control-plane section above shows the current mode.",
              "", "Terminating production after the demonstration is what keeps the bill small: an idle production environment "
              f"still costs {_money(prd['gpu_scaled_to_zero_hourly_usd'] * HOURS_PER_MONTH)} per month, most of it FSx storage."]
    return "\n".join(lines) + "\n"
