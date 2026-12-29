section "GPU validation job (Slurm --gres=gpu:1)"
JOB_OUT="$(as_user "cd $HPC_WORKDIR && sbatch --parsable --wait --partition=gpu --nodes=1 --gres=gpu:1 --time=00:30:00 \
  --output=$HPC_WORKDIR/logs/gpu-%j.out --export=ALL,HPC_WORKDIR=$HPC_WORKDIR workloads/gpu-validation.sh")" || true
JOB_ID="${JOB_OUT%%;*}"
[[ "$JOB_ID" =~ ^[0-9]+$ ]] || { echo "sbatch did not return a job id: $JOB_OUT"; exit 1; }
cat "$HPC_WORKDIR/logs/gpu-$JOB_ID.out"
as_user "sacct -j $JOB_ID --format=JobID,JobName,AllocTRES%40,NodeList,State,ExitCode,Elapsed"
cat "$HPC_WORKDIR/output/gpu-result-$JOB_ID.json"
STATE="$(as_user "sacct -j $JOB_ID -X -n -o State" | tr -d ' ')"
[[ "$STATE" == "COMPLETED" ]] || { echo "GPU job $JOB_ID ended in state $STATE"; exit 1; }
