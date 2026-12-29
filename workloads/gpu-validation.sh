#!/bin/bash
#SBATCH --job-name=gpu-validation
#SBATCH --nodes=1
#SBATCH --gres=gpu:1
#SBATCH --time=00:20:00
# GPU validation: Slurm GPU allocation, NVIDIA driver, GPU visibility, CUDA and a matmul.
set -euo pipefail
: "${HPC_WORKDIR:?}"
echo "node=$(hostname) job=${SLURM_JOB_ID} CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-unset}"
echo "--- Slurm allocation"; scontrol show job "$SLURM_JOB_ID" | grep -Eo '(TRES|AllocTRES|Gres)=[^ ]*' || true
[[ -n "${CUDA_VISIBLE_DEVICES:-}" ]] || { echo "Slurm did not allocate a GPU (CUDA_VISIBLE_DEVICES unset)"; exit 2; }
echo "--- nvidia-smi"; nvidia-smi
nvidia-smi --query-gpu=name,driver_version,memory.total,utilization.gpu --format=csv
echo "--- CUDA toolkit"; (command -v nvcc && nvcc --version) || ls -d /usr/local/cuda* 2>/dev/null || true
python3 "$HPC_WORKDIR/workloads/gpu-sample-job.py" --output "$HPC_WORKDIR/output/gpu-result-${SLURM_JOB_ID}.json"
