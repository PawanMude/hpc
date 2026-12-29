"""actual-resource-inventory.md: what the deployment really created (from the manifest)."""
from __future__ import annotations

from collections import Counter
from typing import Any, Dict

from .common import utc_now


def build_report(m: Dict[str, Any]) -> str:
    lines = [f"# Actual resource inventory: {m['environment']}", "",
             f"- Deployment ID: `{m['deployment_id']}`",
             f"- Account / Region: {m['aws_account_id']} / {m['aws_region']}",
             f"- Source: {m['source']['repository']} @ `{m['source']['commit_sha']}`",
             f"- Created: {m['created_at']}", f"- Generated: {utc_now()}", "",
             "## Summary", "", "| Resource type | Count |", "|---|---:|"]
    for rtype, n in sorted(Counter(r["type"] for r in m["resources"]).items()):
        lines.append(f"| {rtype} | {n} |")
    lines += ["", "## FSx for Lustre", "",
              f"- File system: `{m['fsx']['file_system_id']}` ({m['fsx']['deployment_type']}, {m['fsx']['storage_capacity_gib']} GiB)",
              f"- Security group: `{m['fsx']['security_group_id']}`",
              f"- Subnet / VPC: `{', '.join(m['fsx']['subnet_ids'])}` / `{m['fsx']['vpc_id']}`",
              f"- Lifecycle: {m['fsx']['lifecycle']}", "",
              "## Cluster", ""]
    c = m.get("cluster") or {}
    if c:
        lines += [f"- Name: `{c.get('name')}` (stack `{c.get('stack_id')}`)",
                  f"- Head node: `{c.get('head_node_instance_id')}`",
                  f"- Compute nodes running now: {', '.join(f'`{i}`' for i in c.get('compute_instance_ids', [])) or 'none (scaled to zero)'}"]
    else:
        lines.append("- No cluster recorded yet.")
    lines += ["", "## All resources", "", "| Phase | Type | ID | Stack | Ownership | Deletable |", "|---|---|---|---|---|---|"]
    for r in m["resources"]:
        lines.append(f"| {r['deletion_phase']} | {r['type']} | `{r['id']}` | {r['stack']} | {r['ownership']} | "
                     f"{'yes' if r['deletion_eligible'] else 'no'} |")
    if m.get("protected_resources"):
        lines += ["", "## Protected (never deleted by hpc-terminate)", ""]
        lines += [f"- {p['type']} `{p['id']}`: {p['reason']}" for p in m["protected_resources"]]
    est = m.get("cost_estimate", {})
    lines += ["", "## Estimated ongoing cost", "",
              f"- Hourly: ${est.get('hourly_usd', 0):.4f}", f"- Monthly: ${est.get('monthly_usd', 0):.2f}",
              f"- Pricing: {est.get('pricing_source', 'n/a')} ({est.get('pricing_retrieved_at', 'n/a')})"]
    return "\n".join(lines) + "\n"
