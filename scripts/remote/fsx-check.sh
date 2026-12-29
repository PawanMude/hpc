section "FSx for Lustre on the head node"
mount | grep ' /fsx '
df -h /fsx
lfs df -h /fsx
lfs getstripe /fsx | head -20
section "Cross-node shared file test and parallel I/O (runs on the GPU node via Slurm)"
TOKEN="head-$(date +%s)-$RANDOM"
echo "$TOKEN" > "$HPC_WORKDIR/output/from-head.txt"
chown "$CLUSTER_USER:$CLUSTER_USER" "$HPC_WORKDIR/output/from-head.txt"
JOB_OUT="$(as_user "cd $HPC_WORKDIR && sbatch --parsable --wait --partition=gpu --nodes=1 --time=00:20:00 \
  --output=$HPC_WORKDIR/logs/fsx-io-%j.out --export=ALL,HPC_WORKDIR=$HPC_WORKDIR,EXPECTED_TOKEN=$TOKEN workloads/fsx-io-validation.sh")" || true
JOB_ID="${JOB_OUT%%;*}"
[[ "$JOB_ID" =~ ^[0-9]+$ ]] || { echo "sbatch did not return a job id: $JOB_OUT"; exit 1; }
cat "$HPC_WORKDIR/logs/fsx-io-$JOB_ID.out"
section "Head node reads the file the compute node wrote"
cat "$HPC_WORKDIR/output/from-compute-$JOB_ID.txt"
stat -c '%U:%G %a %n' "$HPC_WORKDIR/output/from-compute-$JOB_ID.txt"
STATE="$(as_user "sacct -j $JOB_ID -X -n -o State" | tr -d ' ')"
[[ "$STATE" == "COMPLETED" ]] || { echo "FSx job $JOB_ID ended in state $STATE"; exit 1; }
