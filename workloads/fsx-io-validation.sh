#!/bin/bash
#SBATCH --job-name=fsx-io-validation
#SBATCH --nodes=1
#SBATCH --ntasks=4
#SBATCH --time=00:15:00
# FSx for Lustre validation from the GPU compute node:
#  - mount, df, lfs df, lfs getstripe evidence
#  - reads the file the head node wrote, writes one back (cross-node sharing)
#  - checks ownership/permissions
#  - lightweight parallel I/O: 4 concurrent 256 MiB writers into a directory striped
#    across all OSTs, then reads back and verifies checksums (about 1 GiB total, deleted after)
set -euo pipefail
: "${HPC_WORKDIR:?}" "${EXPECTED_TOKEN:?}"
OUT="$HPC_WORKDIR/output"
echo "node=$(hostname) user=$(id -un) job=${SLURM_JOB_ID}"
echo "--- mount | grep /fsx"; mount | grep ' /fsx '
echo "--- df -h /fsx"; df -h /fsx
echo "--- lfs df -h /fsx"; lfs df -h /fsx
echo "--- lfs getstripe /fsx (top level)"; lfs getstripe -d /fsx

echo "--- cross-node read"
GOT="$(cat "$OUT/from-head.txt")"
[[ "$GOT" == "$EXPECTED_TOKEN" ]] || { echo "token mismatch: got '$GOT'"; exit 4; }
echo "read head-node token OK"
echo "compute $(hostname) job ${SLURM_JOB_ID} $(date -u +%FT%TZ)" >"$OUT/from-compute-${SLURM_JOB_ID}.txt"
chmod 0644 "$OUT/from-compute-${SLURM_JOB_ID}.txt"
stat -c 'owner=%U:%G mode=%a %n' "$OUT/from-compute-${SLURM_JOB_ID}.txt"
[[ "$(stat -c %U "$OUT/from-compute-${SLURM_JOB_ID}.txt")" == "$(id -un)" ]] || { echo "unexpected owner"; exit 5; }

echo "--- parallel I/O (4 x 256 MiB, striped over all OSTs)"
PIO="$HPC_WORKDIR/pio-${SLURM_JOB_ID}"
mkdir -p "$PIO"
lfs setstripe -c -1 "$PIO"
lfs getstripe -d "$PIO"
START=$(date +%s.%N)
for i in 0 1 2 3; do
  dd if=/dev/urandom of="$PIO/part-$i" bs=4M count=64 conv=fsync status=none &
done
wait
END=$(date +%s.%N)
python3 - "$START" "$END" <<'PY'
import sys
s, e = map(float, sys.argv[1:3])
print(f"write: 1024 MiB in {e - s:.2f} s = {1024 / (e - s):.1f} MiB/s aggregate")
PY
sha256sum "$PIO"/part-* >"$PIO/SHA256SUMS"
sync; echo 3 2>/dev/null >/proc/sys/vm/drop_caches || true
sha256sum -c "$PIO/SHA256SUMS"
lfs getstripe "$PIO/part-0" | head -12
rm -rf "$PIO"
echo "FSx validation on $(hostname) PASSED"
