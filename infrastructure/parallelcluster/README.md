# ParallelCluster

The cluster is deployed with the AWS ParallelCluster CLI (`pcluster create-cluster`), which creates
its own CloudFormation stack named after the cluster (`hpc-<stg|prd>-<id>-cluster`).

* Template: [../../config/cluster-config.yaml](../../config/cluster-config.yaml)
* Rendered with real IDs into `state/<env>/cluster-config.rendered.yaml` by
  [../../scripts/04-deploy-cluster.sh](../../scripts/04-deploy-cluster.sh)
* Validated offline with the ParallelCluster 3.16.4 schema, then with `pcluster create-cluster --dryrun true`
* Version pin: `aws-parallelcluster==3.16.4` in [../../requirements-pipeline.txt](../../requirements-pipeline.txt)

The FSx for Lustre file system is referenced by `FileSystemId` and is never created or deleted by
ParallelCluster. Deleting the cluster is done only by the hpc-terminate repository.
