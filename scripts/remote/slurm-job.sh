section "Sample Slurm job reading and writing /fsx"
printf 'alpha beta gamma\nbeta gamma\ngamma\n' > "$HPC_WORKDIR/input/sample.txt"
chown "$CLUSTER_USER:$CLUSTER_USER" "$HPC_WORKDIR/input/sample.txt"
JOB_OUT="$(as_user "cd $HPC_WORKDIR && sbatch --parsable --wait --partition=gpu --nodes=1 --time=00:20:00 \
  --output=$HPC_WORKDIR/logs/hello-hpc-%j.out --export=ALL,HPC_WORKDIR=$HPC_WORKDIR workloads/hello-hpc.sh")" || true
JOB_ID="${JOB_OUT%%;*}"
[[ "$JOB_ID" =~ ^[0-9]+$ ]] || { echo "sbatch did not return a job id: $JOB_OUT"; exit 1; }
echo "job_id=$JOB_ID"
as_user "sacct -j $JOB_ID --format=JobID,JobName,Partition,NodeList,State,ExitCode,Start,End,Elapsed"
cat "$HPC_WORKDIR"/logs/hello-hpc-"$JOB_ID".out
cat "$HPC_WORKDIR/output/hello-hpc-$JOB_ID.json"
STATE="$(as_user "sacct -j $JOB_ID -X -n -o State" | tr -d ' ')"
[[ "$STATE" == "COMPLETED" ]] || { echo "job $JOB_ID ended in state $STATE"; exit 1; }
