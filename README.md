# sto-ax-bo

<img src="PLD.png">

Use **Ax Bayesian optimization** to propose the next SrTiO3 MD conditions,
evaluate them with RXMD and RHEED, and register the resulting **Q and PV scores**.
The optimizer runs on a local CPU. Each evaluation runs separately on CARC:
A40 MD followed by CPU diffraction/scoring with
[sto-str-qpv](https://github.com/juna718/sto-str-qpv).

Includes the local **Ax trial dashboard**: a searchable trial table, input and
objective plots, complete input details, CSV export, and live local refresh.

```mermaid
flowchart LR
    B[Completed baseline results] --> A[Ax experiment]
    A --> N[Next temperature and incident energy]
    N --> P[Trial input bundle]
    P --> M[CARC A40: RXMD, 20000 steps]
    M --> R[CARC CPU: sto-str-qpv]
    R --> S[Q/PV results archive]
    S --> C[Validate and complete Ax trial]
    C --> A
```

## What is optimized?

| Item | Definition |
| --- | --- |
| Input 1 | `substrate_temperature_K`: 923.15–1023.15 K (650–750 °C) |
| Input 2 | `incident_energy_eV`: 1–3 eV per incident atom |
| Objective 1 | Maximize `quality_score` (Q) |
| Objective 2 | Maximize `phase_velocity_score` (PV) |
| Evaluation | 20,000 MD steps, 1 fs/step, one snapshot every 20 steps: 1,001 frames |
| Diffraction signal | Electron RHEED, 1.5° glancing angle, specular beam (0,0) |

These are two separate objectives, not a weighted sum. They can trade off;
there need not be a single condition that improves both simultaneously.
Bounds are an exploratory neighborhood around 973.15 K and 2 eV/atom and
do not certify potential accuracy across that region.

The baseline counts as one completed observation. By default, Ax uses Sobol
initialization until five completed observations are available, then switches
to its `fast` Bayesian generation strategy. Therefore the first new proposal
is a Sobol sample, not yet a Gaussian-process recommendation. Failed trials do
not supply objective values. See [examples/ax-space.json](examples/ax-space.json).

All remaining MD inputs, model/executable/initial-structure hashes, diffraction
profile, and score-analysis settings are held fixed. Oxygen pressure and laser
fluence in the current RXMD mapping are metadata, not calibrated plume controls,
and are not optimization variables here. Q/PV are exploratory signal descriptors;
larger values have not been established as better physical film quality.

## 1. Install the optimizer locally

Use Python 3.11 or newer and an isolated environment. This package pins
`ax-platform==1.3.1` and uses its public Client API. It does not require a GPU.

Windows Command Prompt (`cmd`):

```bat
git clone https://github.com/juna718/sto-ax-bo.git
cd sto-ax-bo
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install .
.venv\Scripts\python.exe -m sto_ax_bo --help
```

Linux/macOS:

```bash
git clone https://github.com/juna718/sto-ax-bo.git
cd sto-ax-bo
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
sto-ax-bo --help
```

Private repository cloning requires configured GitHub authentication. This
repository contains source code, example settings, and tests. Actual experiment
state, trajectories, scores, compiled models, and credentials remain local.

## 2. Initialize from a completed baseline

Extract the baseline result archive into a directory containing these five
files directly (not one additional nested folder):

```text
baseline-results/
  scores.json
  process20k.json
  manifest.json
  profile.json
  intensities.csv
```

Both the earlier `sto20k-scores.tar.gz` and the new
`sto-str-qpv-results.tar.gz` are supported when they contain these files.
The MD manifest must indicate completion and contain SHA-256 hashes of the
model, RXMD executable, and initial structure. Q and PV must both be finite
for the baseline. The trace must contain all 1,001 selected samples.

```bat
.venv\Scripts\python.exe -m sto_ax_bo init --results C:\path\to\baseline-results
```

This creates `runs/sto-ax/client.json`, `experiment.json`, and a frozen
`workflow-template.tar.gz`. The baseline becomes trial 0. Existing experiments
are never overwritten. For another experiment, supply `--workspace` **before**
the subcommand:

```bat
.venv\Scripts\python.exe -m sto_ax_bo --workspace runs\another-experiment init --results C:\path\to\baseline-results --space examples\ax-space.json
```

## 3. Request the next MD conditions

```bat
.venv\Scripts\python.exe -m sto_ax_bo next
```

For trial 1, the outputs are:

```text
runs/sto-ax/trials/trial-001/
  process.example.json
  proposal.json
  sto-ax-trial-001.tar.gz
```

The process JSON contains the full MD inputs with only temperature and incident
energy changed. The proposal records the parameters, trial index, generation
node, and bundle checksum. The bundle includes the A40 MD adapter, Slurm
scripts, fixed RHEED profile and provenance checks; it does not contain an MLIP.

Repeated `next` calls return the same pending trial until it is completed or
marked failed. Ax's `RUNNING` status means **awaiting external evaluation**;
it does not mean that a Slurm job has been submitted. Copying a bundle to CARC
also does not evaluate it. This CLI never connects to CARC or submits jobs
automatically.

## 4. Evaluate the candidate on CARC

First prepare these existing resources:

- An RXMD executable supporting the pulse-growth/XYZ fixes used by the baseline.
- The same initial slab and A40-compiled SrTiO3 model at the absolute paths in
  the baseline process JSON.
- A Python environment with the MD model runtime and matching libraries.
- A separate CPU environment containing `sto-str-qpv`, plus its electron-mode
  `bulk.exe`, `surf.exe`, and `build.json`.

Follow the [sto-str-qpv setup instructions](https://github.com/juna718/sto-str-qpv#cpu-execution-on-usc-carc)
on a compute node. The tested initial companion revision is
`12bca112b83f570748abd78a5f72cdb05662f4e0`. Coding agents, compilation,
installation, and numerical work on CARC require a compute allocation. For
interactive preparation, use `salloc` followed by `srun --pty bash -l`;
`stmux` can preserve a session but does not replace that allocation.

Upload from Windows cmd; replace `YOUR_USER` with your CARC username:

```bat
scp runs\sto-ax\trials\trial-001\sto-ax-trial-001.tar.gz YOUR_USER@discovery.usc.edu:~/
ssh YOUR_USER@discovery.usc.edu
```

In the CARC shell, extract into a new directory and submit. Replace the account
and all four runtime paths with your actual installation paths:

```bash
RUN="$HOME/sto-ax-trial-001"
mkdir "$RUN" && tar -xzf "$HOME/sto-ax-trial-001.tar.gz" -C "$RUN"
bash "$RUN/submit.sh" YOUR_ACCOUNT \
  /absolute/path/to/rxmdnn \
  /absolute/path/to/md-venv/bin/python \
  /absolute/path/to/sto-str-qpv/.venv/bin/python \
  /absolute/path/to/str-electron
```

`submit.sh` performs lightweight checks and submits an A40 job, then a CPU job
with an `afterok` dependency. The MD job checks model, executable, and slab
hashes against the baseline before running. The CPU job checks the score
functions before calling `sto-str-qpv`. No training is performed.

Default requests are one A40, four CPUs, 32 GB, and up to 48 hours for MD;
one CPU, 8 GB, and up to 12 hours for postprocessing. These limits are not
runtime guarantees. The previous baseline required roughly 20 A40 hours.
Only submit trials you intend to evaluate. The scripts use the CARC module
versions from the original workflow; review them if your environment changes.

```bash
MD=$(cat "$RUN/md.job")
CPU=$(cat "$RUN/cpu.job")
sacct -X -j "$MD,$CPU" --format=JobID,JobName,State%24,Elapsed,ExitCode
```

Repeated submission reuses saved job IDs. It does not retry failed jobs. Inspect
logs and use a fresh trial directory for a deliberate rerun of the same inputs;
do not submit duplicate evaluations while earlier jobs are still running.

## 5. Download results, then register them

After **both jobs complete**, download the path printed by the submitter.
The archive is under `analysis-CPU_JOB_ID`. In Windows cmd:

```bat
scp YOUR_USER@discovery.usc.edu:/absolute/run/path/analysis-CPU_JOB_ID/sto-str-qpv-results.tar.gz .
mkdir trial-001-results
tar -xzf sto-str-qpv-results.tar.gz -C trial-001-results
.venv\Scripts\python.exe -m sto_ax_bo complete --trial 1 --results trial-001-results
```

Only after successful registration, request the next candidate:

```bat
.venv\Scripts\python.exe -m sto_ax_bo next
```

Completion validates the executed process against that exact proposal, the
model/executable/slab hashes, the full time grid, intensity/profile checksums,
and fixed scoring settings. Missing files produce a direct message instead of
silently completing a trial. Repeating completion with the same result is
idempotent; attaching different results to an already recorded trial fails.

Undefined Q or PV is stored as an unevaluable/failed trial with its reason.
It is never replaced with zero. An infrastructure failure can be recorded with:

```bat
.venv\Scripts\python.exe -m sto_ax_bo fail --trial 1 --reason "MD failed; see the Slurm log"
```

This changes local Ax state; it does not cancel Slurm jobs. Inspect or cancel
any still-running evaluation separately before requesting another trial.

```bat
.venv\Scripts\python.exe -m sto_ax_bo status
```

The two finite observed scores are passed to Ax without an asserted standard
error (SEM is unknown). A fixed MD seed supports consistent comparisons but
does not measure stochastic uncertainty. Independent repeats and scientific
validation are needed before interpreting an apparent optimum.

## Local trial dashboard

Version 0.2.0 includes the same dashboard originally served by the local RXMD
workflow at `http://127.0.0.1:8766/`. Its HTML, styles, charts, and interactions
are preserved. The server now ships inside the installed package.

After initializing an experiment, start it from the repository root:

```bat
.venv\Scripts\python.exe -m sto_ax_bo dashboard --open
```

Or double-click `Open-Ax-Dashboard.cmd`. Both use `runs/sto-ax` in the checkout.
Keep the terminal open while viewing the dashboard; press Ctrl+C to stop it.
On Linux/macOS, use `sto-ax-bo dashboard --open` in the installed environment.

To view an existing experiment without copying or reinitializing it:

```bat
.venv\Scripts\python.exe -m sto_ax_bo --workspace "C:\path\to\existing\runs\sto-ax" dashboard --open
```

The Windows launcher also accepts that workspace as its first argument:
`Open-Ax-Dashboard.cmd "C:\path\to\existing\runs\sto-ax"`.
For another workspace running simultaneously, add `--port 8767` to the Python
command. The standalone entry point is also available:

```bash
sto-ax-dashboard --workspace /path/to/runs/sto-ax --port 8766 --open
```

The viewer provides:

- Total, completed, awaiting-results, and failed/abandoned trial counts.
- A searchable, status-filtered table of inputs, Q/PV, Ax state, and proposal method.
- Selectable temperature/energy and Q/PV scatter plots.
- Complete process inputs and trial records, including failure reasons.
- CSV export of all trials, manual refresh, and automatic refresh every five
  seconds while the browser tab is visible.

It reads `client.json` and `experiment.json` using Python's standard library;
viewing a workspace does not import Torch or deserialize Ax objects. It binds
only to `127.0.0.1`. An existing server for the same workspace is reused; a
different application/workspace on that port produces an error.

This is a **read-only local viewer**. Trial inputs are reconstructed from the
saved baseline configuration plus the Ax trial parameters, not fetched from
CARC. Ax `RUNNING` appears as **Awaiting results**; CARC job status is explicitly
**Not synced**. Download results and run `complete` in the CLI to update the
dashboard. It does not submit jobs, register results, or propose new trials
from the browser. Objective points show observations, not a fitted surrogate
or a computed Pareto frontier. Private experiment state is not bundled with
the dashboard source.

## Existing experiments and legacy bundles

The original `ax_bo.py` experiment layout is supported. `status` can inspect
that existing workspace without changing its client snapshot. Use the same
Ax version and the explicit workspace path; do not run `init` there again.
The new package does not migrate or overwrite your current experiment.

An existing workspace keeps its frozen legacy template. Its `next` command
therefore continues to return the legacy bundle and submission procedure.
For a **new** experiment that deliberately needs the old workflow, pass
`init --template /path/to/rxmd-score20k.tar.gz`. The template's RHEED profile
and score-function fingerprint must match the baseline. Otherwise omit
`--template` to use the new companion-repository integration.

Keep `client.json`, `experiment.json`, the frozen template and trial receipts
together. Do not mix workspace copies, edit proposed inputs, or change scoring
settings mid-experiment. Back up the workspace before changing dependency
versions. Result imports are validated but this package does not independently
recompute the score formulas; that calculation belongs to `sto-str-qpv`.

## Tests and references

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
```

Tests use clearly synthetic objective values in temporary experiments. They
exercise the real Ax implementation, persistence, repeated proposals,
provenance rejection, failed/undefined results, and the transition from Sobol
to Bayesian generation after five completed observations. They do not execute
a production MD job or assert physical accuracy.
Dashboard tests cover saved-score decoding, zero versus missing scores,
live refresh, read-only HTTP access, and the packaged HTML asset.

- [Ax multi-objective optimization](https://ax.dev/docs/recipes/multi-objective-optimization/)
- [Ax generation-strategy configuration](https://ax.dev/docs/recipes/influence-gs-choice/)
- [sto-str-qpv companion repository](https://github.com/juna718/sto-str-qpv)

GPL-3.0; see [LICENSE](LICENSE) and [PROVENANCE.md](PROVENANCE.md).
