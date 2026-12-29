#!/bin/bash
#SBATCH --job-name=hello-hpc
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --time=00:10:00
# Sample HPC job: reads an input file from /fsx, processes it (word frequency),
# writes the result to /fsx and records status, timing and output location.
set -euo pipefail
: "${HPC_WORKDIR:?HPC_WORKDIR must point at the /fsx validation directory}"
START_NS=$(date +%s%N)
INPUT="$HPC_WORKDIR/input/sample.txt"
OUTPUT_DIR="$HPC_WORKDIR/output"
RESULT="$OUTPUT_DIR/hello-hpc-${SLURM_JOB_ID}.txt"
SUMMARY="$OUTPUT_DIR/hello-hpc-${SLURM_JOB_ID}.json"

echo "job=${SLURM_JOB_ID} node=$(hostname) user=$(id -un) start=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
[[ -r "$INPUT" ]] || { echo "cannot read $INPUT"; exit 2; }
grep -q ' /fsx ' < <(mount) || { echo "/fsx is not mounted on $(hostname)"; exit 3; }

tr -s '[:space:]' '\n' <"$INPUT" | grep -v '^$' | sort | uniq -c | sort -rn >"$RESULT"
LINES=$(wc -l <"$INPUT")
WORDS=$(wc -w <"$INPUT")
END_NS=$(date +%s%N)
ELAPSED_MS=$(( (END_NS - START_NS) / 1000000 ))

cat >"$SUMMARY" <<JSON
{"job_id": "${SLURM_JOB_ID}", "node": "$(hostname)", "status": "COMPLETED",
 "input": "$INPUT", "output": "$RESULT", "lines": $LINES, "words": $WORDS,
 "elapsed_ms": $ELAPSED_MS, "finished_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"}
JSON
cat "$RESULT"
echo "result written to $RESULT in ${ELAPSED_MS} ms"
