# --- prelude (runs as root on the head node through SSM) ---
export PATH="/opt/slurm/bin:/usr/local/bin:/usr/bin:/bin:$PATH"
CLUSTER_USER="ec2-user"
section() { printf '\n===== %s (%s) =====\n' "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; }
as_user() { sudo -iu "$CLUSTER_USER" bash -lc "$*"; }
mkdir -p "$HPC_WORKDIR/workloads" "$HPC_WORKDIR/input" "$HPC_WORKDIR/output" "$HPC_WORKDIR/logs"
aws s3 sync "s3://$HPC_BUCKET/artifacts/$HPC_ENV/$HPC_DEPLOYMENT_ID/workloads/" "$HPC_WORKDIR/workloads/" \
  --region "$HPC_REGION" --only-show-errors
chmod 0755 "$HPC_WORKDIR"/workloads/*
chown -R "$CLUSTER_USER:$CLUSTER_USER" "$HPC_WORKDIR"
# --- end prelude ---
