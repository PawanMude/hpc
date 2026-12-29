# Production cost estimate

- Region: us-east-1
- Pricing source: Price List bulk offer files snapshot (2026-12-29T18:40:00Z)
- Pricing retrieved: 2026-12-29T18:40:00Z
- Generated: 2026-12-29T19:25:11Z
- On-demand Linux rates, USD, excluding tax, credits and Savings Plans.

## Cost per resource

| Resource | Hourly | Daily | Monthly (730 h) |
|---|---:|---:|---:|
| FSx for Lustre SCRATCH_2 storage | $0.2301 | $5.52 | $168.00 |
| Head node EC2 (t8i.medium) | $0.0499 | $1.20 | $36.44 |
| GPU compute EC2 (g4dn.xlarge) | $0.5260 | $12.62 | $383.98 |
| EBS gp3 root volumes | $0.0088 | $0.21 | $6.40 |
| NAT Gateway hours | $0.0450 | $1.08 | $32.85 |
| NAT Gateway data processing | $0.0037 | $0.09 | $2.74 |
| Public IPv4 addresses | $0.0100 | $0.24 | $7.30 |
| CloudWatch Logs ingestion | $0.0042 | $0.10 | $3.04 |
| CloudWatch alarm (FSx capacity) | $0.0001 | $0.0033 | $0.10 |
| **Total (cluster running, GPU busy)** | **$0.8779** | **$21.07** | **$640.85** |

## Runtime scenarios

| Runtime | GPU busy the whole time | GPU scaled to zero (head + FSx + network) | FSx left after cluster deleted (FSx only) |
|---|---:|---:|---:|
| 1 hour | $0.88 | $0.35 | $0.23 |
| 2 hours | $1.76 | $0.69 | $0.46 |
| 4 hours | $3.51 | $1.39 | $0.92 |
| 8 hours | $7.02 | $2.78 | $1.84 |
| 24 hours | $21.07 | $8.34 | $5.53 |
| 7 days | $147.48 | $58.38 | $38.69 |
| 30 days | $632.07 | $250.20 | $165.80 |

## FSx for Lustre keeps billing after the cluster is deleted

The file system is created by its own CloudFormation stack, not by ParallelCluster. Deleting the cluster with ParallelCluster leaves it in place. Until hpc-terminate removes it, it bills for the full 1,200 GiB of provisioned capacity: $0.23 per hour, $5.53 per day, $168.10 per month. With the network still present (NAT Gateway and its address) it is $204.60 per month.

## Savings from complete termination

Terminating everything stops $0.88 per hour while the GPU is busy, or $0.35 per hour when it has scaled to zero. Over 30 days that avoids $250.20 (idle GPU) to $632.07 (busy GPU).

## Budget gate

- Planned runtime: 24 h
- Limit: $40.00
- Monthly AWS Budgets alert: $400.00

## Assumptions and cost risks

- Root volumes are 40 GiB gp3 (ParallelCluster AMI default); the real size is recorded in actual-resource-inventory.md.
- NAT data processing assumes 2.0 GB/day; S3 traffic uses the free gateway endpoint instead.
- CloudWatch Logs ingestion assumes 0.2 GB/day.
- Public IPv4: head node address plus the NAT Gateway Elastic IP.
- Not included: data transfer out to the internet and the DynamoDB table created by ParallelCluster (small; managed DNS is disabled, so no Route 53 hosted zone), AWS Budgets (first two budgets free), and any Spot or Savings Plans discounts.
- Risks: the GPU node not scaling down (check ScaledownIdletime), forgetting to delete FSx, NAT data spikes, repeated pipeline runs, and log retention growth.
- SCRATCH_2 is billed for provisioned capacity whether or not it is used.
