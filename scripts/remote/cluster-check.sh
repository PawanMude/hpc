section "ParallelCluster and Slurm"
cat /opt/parallelcluster/.bootstrapped 2>/dev/null || true
as_user "sinfo"
as_user "sinfo -N -l"
as_user "squeue"
as_user "scontrol show partition gpu"
as_user "scontrol show nodes | grep -E 'NodeName|Gres|State' || true"
as_user "sacct -X --starttime now-1days --format=JobID,JobName,Partition,State,ExitCode,Elapsed || true"
section "FSx mount on the head node"
mount | grep ' /fsx ' || { echo "FSx is not mounted on the head node"; exit 1; }
