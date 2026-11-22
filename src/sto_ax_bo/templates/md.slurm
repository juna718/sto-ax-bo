#!/bin/bash -l
#SBATCH --job-name=sto-ax-md
#SBATCH --partition=gpu
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --gpus-per-task=a40:1
#SBATCH --mem=32G
#SBATCH --time=2-00:00:00
set -eo pipefail
module purge
module load gcc/13.3.0 python/3.11.9 cuda/12.6.3 openmpi/5.0.5 cmake/3.29.4
set -u
: "${SLURM_JOB_ID:?Submit with sbatch}"
work=${1:?Workflow directory}
executable=${2:?Compiled RXMD executable}
py=${3:?Absolute MD environment python path}
export PYTHONNOUSERSITE=1 OMP_NUM_THREADS=${SLURM_CPUS_PER_TASK:-4}
torch_lib=$("$py" -c 'from pathlib import Path; import torch; print(Path(torch.__file__).parent / "lib")')
export LD_LIBRARY_PATH="$torch_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
cd "$work"
srun "$py" -u md_driver.py "$executable"
