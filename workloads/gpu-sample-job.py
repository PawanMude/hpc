#!/usr/bin/env python3
"""Small GPU validation workload: matrix multiplication on the NVIDIA GPU.

Backends, tried in order:
  1. PyTorch with CUDA (if installed in the node's Python)
  2. CuPy (if installed)
  3. A tiny CUDA C kernel compiled with nvcc (the ParallelCluster AMI ships the CUDA toolkit)

The GPU result is checked against a pure-Python reference on a small matrix, so the check
needs no third-party packages. Writes a JSON summary to --output. Exit code 0 only if a GPU
computation ran and matched the reference.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import shutil
import socket
import subprocess
import tempfile
import time

N_CHECK = 64          # verified element by element against pure Python
N_TIMED = 2048        # timed only (torch/cupy backends)


def reference(a, b, n):
    return [[sum(a[i][k] * b[k][j] for k in range(n)) for j in range(n)] for i in range(n)]


def max_abs_diff(x, y):
    return max(abs(x[i][j] - y[i][j]) for i in range(len(x)) for j in range(len(x)))


def try_torch(a, b):
    import torch  # noqa: PLC0415
    if not torch.cuda.is_available():
        raise RuntimeError("torch installed but CUDA not available")
    dev = torch.device("cuda:0")
    ta = torch.tensor(a, dtype=torch.float64, device=dev)
    tb = torch.tensor(b, dtype=torch.float64, device=dev)
    small = (ta @ tb).cpu().tolist()
    big = torch.rand(N_TIMED, N_TIMED, device=dev, dtype=torch.float32)
    torch.cuda.synchronize()
    t0 = time.time()
    for _ in range(10):
        big @ big
    torch.cuda.synchronize()
    secs = (time.time() - t0) / 10
    return small, {"backend": "pytorch", "device": torch.cuda.get_device_name(0),
                   "cuda_version": torch.version.cuda, "timed_n": N_TIMED,
                   "tflops_fp32": round(2 * N_TIMED ** 3 / secs / 1e12, 3)}


def try_cupy(a, b):
    import cupy as cp  # noqa: PLC0415
    ca = cp.asarray(a, dtype=cp.float64)
    cb = cp.asarray(b, dtype=cp.float64)
    small = cp.asnumpy(ca @ cb).tolist()
    big = cp.random.rand(N_TIMED, N_TIMED, dtype=cp.float32)
    cp.cuda.Device(0).synchronize()
    t0 = time.time()
    for _ in range(10):
        big @ big
    cp.cuda.Device(0).synchronize()
    secs = (time.time() - t0) / 10
    props = cp.cuda.runtime.getDeviceProperties(0)
    return small, {"backend": "cupy", "device": props["name"].decode(), "timed_n": N_TIMED,
                   "tflops_fp32": round(2 * N_TIMED ** 3 / secs / 1e12, 3)}


CUDA_SRC = r"""
#include <cstdio>
#include <cstdlib>
__global__ void matmul(const double* A, const double* B, double* C, int n) {
  int r = blockIdx.y * blockDim.y + threadIdx.y, c = blockIdx.x * blockDim.x + threadIdx.x;
  if (r < n && c < n) { double s = 0; for (int k = 0; k < n; ++k) s += A[r*n+k] * B[k*n+c]; C[r*n+c] = s; }
}
int main(int argc, char** argv) {
  int n = atoi(argv[1]); size_t bytes = (size_t)n * n * sizeof(double);
  double *A = (double*)malloc(bytes), *B = (double*)malloc(bytes), *C = (double*)malloc(bytes);
  for (int i = 0; i < n*n; ++i) if (scanf("%lf", &A[i]) != 1) return 3;
  for (int i = 0; i < n*n; ++i) if (scanf("%lf", &B[i]) != 1) return 3;
  double *dA, *dB, *dC;
  if (cudaMalloc(&dA, bytes) != cudaSuccess) { fprintf(stderr, "cudaMalloc failed\n"); return 2; }
  cudaMalloc(&dB, bytes); cudaMalloc(&dC, bytes);
  cudaMemcpy(dA, A, bytes, cudaMemcpyHostToDevice); cudaMemcpy(dB, B, bytes, cudaMemcpyHostToDevice);
  dim3 t(16, 16), g((n + 15) / 16, (n + 15) / 16);
  matmul<<<g, t>>>(dA, dB, dC, n);
  cudaError_t e = cudaDeviceSynchronize();
  if (e != cudaSuccess) { fprintf(stderr, "kernel failed: %s\n", cudaGetErrorString(e)); return 2; }
  cudaMemcpy(C, dC, bytes, cudaMemcpyDeviceToHost);
  cudaDeviceProp p; cudaGetDeviceProperties(&p, 0); fprintf(stderr, "DEVICE %s\n", p.name);
  for (int i = 0; i < n*n; ++i) printf("%.10f\n", C[i]);
  return 0;
}
"""


def try_nvcc(a, b):
    nvcc = shutil.which("nvcc") or ("/usr/local/cuda/bin/nvcc" if os.path.exists("/usr/local/cuda/bin/nvcc") else None)
    if not nvcc:
        raise RuntimeError("nvcc not found")
    n = len(a)
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / "matmul.cu"
        exe = pathlib.Path(tmp) / "matmul"
        src.write_text(CUDA_SRC)
        subprocess.run([nvcc, "-O2", "-o", str(exe), str(src)], check=True, capture_output=True, text=True)
        data = "\n".join(str(v) for row in a for v in row) + "\n" + "\n".join(str(v) for row in b for v in row) + "\n"
        proc = subprocess.run([str(exe), str(n)], input=data, capture_output=True, text=True, check=True, timeout=120)
    vals = [float(x) for x in proc.stdout.split()]
    device = next((l.split(" ", 1)[1] for l in proc.stderr.splitlines() if l.startswith("DEVICE ")), "unknown")
    return [vals[i * n:(i + 1) * n] for i in range(n)], {"backend": "cuda-c (nvcc)", "device": device}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    random.seed(42)
    a = [[random.uniform(-1, 1) for _ in range(N_CHECK)] for _ in range(N_CHECK)]
    b = [[random.uniform(-1, 1) for _ in range(N_CHECK)] for _ in range(N_CHECK)]
    t0 = time.time()
    ref = reference(a, b, N_CHECK)
    cpu_secs = time.time() - t0

    errors, result, info = [], None, {}
    for fn in (try_torch, try_cupy, try_nvcc):
        try:
            t0 = time.time()
            result, info = fn(a, b)
            info["gpu_seconds"] = round(time.time() - t0, 3)
            break
        except Exception as exc:  # noqa: BLE001 - record and try the next backend
            errors.append(f"{fn.__name__}: {exc}")
    summary = {"host": socket.gethostname(), "slurm_job_id": os.environ.get("SLURM_JOB_ID"),
               "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
               "check_matrix_n": N_CHECK, "cpu_reference_seconds": round(cpu_secs, 3),
               "backend_errors": errors, **info}
    if result is None:
        summary["status"] = "FAILED"
        summary["reason"] = "no GPU backend could run"
    else:
        diff = max_abs_diff(result, ref)
        summary["max_abs_diff_vs_cpu"] = diff
        summary["status"] = "PASSED" if diff < 1e-9 else "FAILED"
    pathlib.Path(args.output).write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
