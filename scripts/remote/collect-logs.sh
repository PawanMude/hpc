section "Copy job logs and outputs to the evidence prefix"
aws s3 sync "$HPC_WORKDIR/logs/" "s3://$HPC_BUCKET/evidence/$HPC_ENV/$HPC_DEPLOYMENT_ID/job-logs/" --region "$HPC_REGION" --only-show-errors
aws s3 sync "$HPC_WORKDIR/output/" "s3://$HPC_BUCKET/evidence/$HPC_ENV/$HPC_DEPLOYMENT_ID/job-output/" --region "$HPC_REGION" --only-show-errors
as_user "sacct -a --starttime now-2days --format=JobID,JobName,Partition,NodeList,State,ExitCode,Elapsed,AllocTRES%40"
