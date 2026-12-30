# Combined cost estimate (staging + production + control plane)

- Pricing source: Price List bulk offer files snapshot (2026-12-29T18:40:00Z) (retrieved 2026-12-29T18:40:00Z)
- Generated: 2026-12-30T03:58:36Z

## Per environment

| | Hourly | Daily | Monthly |
|---|---:|---:|---:|
| staging | $0.8779 | $21.07 | $640.85 |
| production | $0.8779 | $21.07 | $640.85 |
| both at once | $1.7558 | $42.14 | $1,281.70 |

## Control plane (shared, always on)

| Item | Monthly |
|---|---:|
| KMS keys (registry encryption, manifest HMAC, teardown HMAC) | $3.00 |
| S3 registry + artifacts (~2 GB, ~2,000 PUTs) | $0.06 |
| CodeBuild general1.small minutes | $0.75 |
| CodePipeline V2 action minutes | $0.10 |
| **Total** | **$3.91** |

## Runtime scenarios

The intended lifecycle never runs both environments together: staging is terminated before production is deployed.

| Runtime | Staging only | Production only | Both together | Production, GPU scaled to zero |
|---|---:|---:|---:|---:|
| 1 hour | $0.88 | $0.88 | $1.76 | $0.35 |
| 2 hours | $1.76 | $1.76 | $3.51 | $0.69 |
| 4 hours | $3.51 | $3.51 | $7.02 | $1.39 |
| 8 hours | $7.02 | $7.02 | $14.05 | $2.78 |
| 24 hours | $21.07 | $21.07 | $42.14 | $8.34 |
| 7 days | $147.48 | $147.48 | $294.97 | $58.38 |
| 30 days | $632.07 | $632.07 | $1,264.14 | $250.20 |

## Typical proof-of-concept run

Current pipeline mode: **production only (staging disabled)** (config/deployment-config.yaml `pipeline.staging_enabled`).

| | With staging (4 h) | Production only |
|---|---:|---:|
| Staging, 4 hours, GPU busy | $3.51 | $0.00 |
| Production, 24 hours, GPU busy for 2 | $9.40 | $9.40 |
| Control plane, one month | $4.75 | $3.91 |
| **Total** | **$17.66** | **$13.31** |

The control plane costs less without staging because each run uses about 150 build minutes instead of 270. The control-plane section above shows the current mode.

Terminating production after the demonstration is what keeps the bill small: an idle production environment still costs $253.67 per month, most of it FSx storage.
