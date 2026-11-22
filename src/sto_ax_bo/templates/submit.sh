#!/bin/bash
# Lightweight checks/submission only. All numerical work runs in Slurm jobs.
set -euo pipefail
work=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
account=${1:?Usage: bash submit.sh ACCOUNT RXMD_EXE MD_PYTHON QPV_PYTHON STR_SOLVER}
rxmd=${2:?RXMD executable path}
mdpy=${3:?MD python path}
qpvpy=${4:?QPV python path}
solver=${5:?Electron STR build directory}
for path in "$rxmd" "$mdpy" "$qpvpy" "$solver/bulk.exe" "$solver/surf.exe"; do
    [[ "$path" = /* && -x "$path" ]] || { echo "Expected an absolute executable path: $path" >&2; exit 1; }
done
[[ -s "$solver/build.json" ]] || { echo "Missing solver build.json" >&2; exit 1; }
for value in "$account" "$rxmd" "$mdpy" "$qpvpy" "$solver"; do
    [[ "$value" != *$'\n'* && "$value" != *$'\r'* ]] || { echo "Arguments cannot contain newlines" >&2; exit 1; }
done
cd "$work"
exec 9>>submission.lock
flock -n 9 || { echo "Another submission is in progress" >&2; exit 1; }
if [[ -s runtime.args ]]; then
    mapfile -t saved < runtime.args
    [[ "${#saved[@]}" -eq 5 && "${saved[0]}" = "$account" && "${saved[1]}" = "$rxmd" && "${saved[2]}" = "$mdpy" && "${saved[3]}" = "$qpvpy" && "${saved[4]}" = "$solver" ]] || { echo "Runtime paths/account changed; use a new trial directory" >&2; exit 1; }
else
    printf '%s\n' "$account" "$rxmd" "$mdpy" "$qpvpy" "$solver" > runtime.args
fi
if [[ ! -s md.job ]]; then
    job=$(sbatch --parsable --account="$account" --chdir="$work" --output="$work/md-%j.log" \
        "$work/md.slurm" "$work" "$rxmd" "$mdpy")
    [[ "${job%%;*}" =~ ^[0-9]+$ ]] || { echo "Unexpected sbatch job ID" >&2; exit 1; }
    printf '%s\n' "${job%%;*}" > md.job
fi
md=$(cat md.job)
if [[ ! -s cpu.job ]]; then
    job=$(sbatch --parsable --account="$account" --chdir="$work" --output="$work/cpu-%j.log" \
        --dependency="afterok:$md" --kill-on-invalid-dep=yes \
        "$work/cpu.slurm" "$work" "$qpvpy" "$solver")
    [[ "${job%%;*}" =~ ^[0-9]+$ ]] || { echo "Unexpected sbatch job ID" >&2; exit 1; }
    printf '%s\n' "${job%%;*}" > cpu.job
fi
cpu=$(cat cpu.job)
printf 'MD job: %s; dependent CPU job: %s\n' "$md" "$cpu"
printf 'Monitor: squeue -j %s,%s\n' "$md" "$cpu"
printf 'Results: %s/analysis-%s/sto-str-qpv-results.tar.gz\n' "$work" "$cpu"
