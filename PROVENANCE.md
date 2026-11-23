# Provenance

Extracted and adapted on 2026-11-21 from the locally developed
`workflows/pld-rheed/ax_bo.py` and its CARC evaluation workflow in the GPL-3.0
[RXMD checkout](https://github.com/KenichiNomura/rxmd-dev).
The checkout's tracked base was `66601b9`; the local Ax integration was not
part of that upstream commit.

The Ax configuration preserves the original two inputs, two maximization
objectives, random seed, five-observation initialization, and public Ax 1.3.1
Client API. New packaging adds an installable CLI, portable CARC runtime
arguments, stricter result validation and tests. The bundled RXMD Python
adapter is extracted from the local `pipeline.py`; no RXMD Fortran sources,
MLIP weights, compiled executables, or research datasets are redistributed.

Diffraction and scoring are performed by the separately installed
[sto-str-qpv](https://github.com/juna718/sto-str-qpv) package and the external
[sim-trhepd-rheed](https://github.com/sim-trhepd-rheed/sim-trhepd-rheed) solver.
Their attribution and scientific limitations remain applicable. This repository
does not copy the notebook score functions or experimental notebook data.

All committed test evaluations are synthetic and confined to temporary Ax
experiments. The user's live experiment state and pending proposals are not
included in this repository.

The 0.2.0 dashboard was ported on 2026-11-23 from the local workflow's
`ax_dashboard.py`, `ax_dashboard.html`, and `test_ax_dashboard.py`.
The HTML/CSS/JavaScript is preserved unchanged. Server changes are limited
to portable workspace defaults, package/CLI entry points, startup error
handling, and exclusive port binding on Windows. The Windows launcher targets
this package's local environment.
No experiment state, trial results, or user-specific runtime paths are
embedded in the dashboard asset.
