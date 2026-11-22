#!/bin/bash -l
#SBATCH --job-name=sto-ax-qpv
#SBATCH --partition=main
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=12:00:00
set -eo pipefail
module purge
module load gcc/13.3.0 python/3.11.9
set -u
: "${SLURM_JOB_ID:?Submit with sbatch}"
work=${1:?Workflow directory}
py=${2:?Python environment with sto-str-qpv installed}
solver=${3:?Electron STR build directory}
export PYTHONNOUSERSITE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
cd "$work"
"$py" - <<'PY'
import hashlib
import json
from pathlib import Path
from sto_str_qpv import notebook_scores
contract = json.loads(Path("scoring-contract.json").read_text())
actual = hashlib.sha256(Path(notebook_scores.__file__).read_bytes()).hexdigest()
if actual != contract["score_functions_sha256"]:
    raise SystemExit("Installed Q/PV score functions differ from the baseline")
PY
out="$work/analysis-$SLURM_JOB_ID"
srun "$py" -m sto_str_qpv run "$work/md" --profile "$work/rheed.example.json" \
    --solver-dir "$solver" --output "$out"
printf 'Results: %s/sto-str-qpv-results.tar.gz\n' "$out"
