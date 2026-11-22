"""RXMD driver adapted from the local GPL-3.0 pld-rheed workflow (2026-11-21)."""
from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

LIMIT = 2_147_483_647


SYMBOLS = ("X H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
           "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr "
           "Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr "
           "Ra Ac Th Pa U Np Pu Am Cm Bk Cf").split()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def number(value, name, minimum=None, positive=False):
    if isinstance(value, bool):
        raise ValueError(f"{name}: expected a number")
    value = float(value)
    if not math.isfinite(value) or (minimum is not None and value < minimum) or (positive and value <= 0):
        raise ValueError(f"{name}: invalid value {value}")
    return value


def integer(value, name, minimum=1):
    n = number(value, name, minimum=minimum)
    if n != int(n) or n > LIMIT:
        raise ValueError(f"{name}: expected an integer <= {LIMIT}")
    return int(n)


def vector(values, count, name, converter=number):
    if not isinstance(values, list) or len(values) != count:
        raise ValueError(f"{name}: expected {count} values")
    return [converter(v, name) for v in values]


def resolve(base, value):
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fresh_directory(path):
    path = Path(path).resolve()
    if path.exists():
        raise ValueError(f"Output already exists; choose a new directory: {path}")
    path.mkdir(parents=True)
    return path


def read_xyz(path):
    """Strict extxyz reader; accepts exactly one frame and respects Properties."""
    with Path(path).open(encoding="utf-8-sig") as stream:
        count = integer(stream.readline().strip(), "XYZ atom count")
        header = dict(re.findall(r'(\w+)=("[^"]*"|\S+)', stream.readline()))
        if "Lattice" not in header or "Properties" not in header:
            raise ValueError(f"{path}: Lattice and Properties are required")
        lattice = [number(v, "lattice") for v in header["Lattice"].strip('"').split()]
        if len(lattice) != 9:
            raise ValueError("Lattice must contain 9 values")
        fields = header["Properties"].strip('"').split(":")
        if len(fields) % 3:
            raise ValueError("Malformed XYZ Properties")
        columns = 0
        schema = {}
        for i in range(0, len(fields), 3):
            name, kind, width = fields[i:i + 3]
            if name in schema:
                raise ValueError(f"Duplicate XYZ property {name}")
            width = integer(width, "property width")
            schema[name] = (columns, kind, width)
            columns += width
        if schema.get("pos", (None, None, None))[1:] != ("R", 3):
            raise ValueError("XYZ requires pos:R:3")
        species = "species" if "species" in schema else "Z"
        expected_kind = "S" if species == "species" else "I"
        if schema.get(species, (None, None, None))[1:] != (expected_kind, 1):
            raise ValueError("XYZ requires species:S:1 or Z:I:1")
        atoms = []
        for i in range(count):
            row = stream.readline().split()
            if len(row) != columns:
                raise ValueError(f"{path}: atom {i + 1} has {len(row)} columns; Properties declares {columns}. "
                                 "Regenerate legacy RXMD snapshots with the corrected XYZ writer.")
            value = row[schema[species][0]]
            if species == "Z":
                z = integer(value, "atomic number")
                if z >= len(SYMBOLS):
                    raise ValueError("Unsupported atomic number")
                value = SYMBOLS[z]
            if value not in SYMBOLS[1:]:
                raise ValueError(f"Unknown element {value}")
            start = schema["pos"][0]
            atoms.append((value, *[number(v, "position") for v in row[start:start + 3]]))
        if stream.read().strip():
            raise ValueError("Use one snapshot per XYZ file, not a multi-frame trajectory")
    return [lattice[i:i + 3] for i in (0, 3, 6)], atoms


def prepare(config_path, output):
    config_path = Path(config_path).resolve()
    cfg = read_json(config_path)
    if cfg.get("schema_version") != 1:
        raise ValueError("Expected schema_version=1")
    process, mapping, md = cfg["process"], cfg["mapping"], cfg["md"]
    if mapping.get("mode") != "exploratory":
        raise ValueError("Only explicit exploratory mapping is implemented; no calibrated plume model is supplied")
    temp = number(process["substrate_temperature_K"], "substrate_temperature_K", positive=True)
    pressure = number(process["oxygen_pressure_Pa"], "oxygen_pressure_Pa", minimum=0)
    fluence = number(process["laser_fluence_J_cm2"], "laser_fluence_J_cm2", positive=True)
    hz = number(process["repetition_rate_Hz"], "repetition_rate_Hz", positive=True)
    compression = number(mapping["time_compression_factor"], "time_compression_factor", minimum=1)
    dt = number(md["timestep_fs"], "timestep_fs", positive=True)
    period_exact = 1e15 / hz / compression / dt
    period = integer(round(period_exact), "compressed pulse period")
    if abs(period - period_exact) / period_exact > .01:
        raise ValueError("Pulse period rounding exceeds 1%; reduce timestep or time compression")
    dose = integer(mapping["atoms_per_pulse"], "atoms_per_pulse")
    interval = integer(mapping["insertion_interval_steps"], "insertion_interval_steps")
    if (dose - 1) * interval >= period:
        raise ValueError("Pulse atoms do not fit inside the compressed pulse period")
    energy = number(mapping["incident_energy_eV"], "incident_energy_eV", minimum=0)
    stoich = vector(mapping["Sr_Ti_O_ratio"], 3, "Sr_Ti_O_ratio", integer)
    nsteps = integer(md["steps"], "steps")
    if nsteps > 999_999_999:
        raise ValueError("RXMD snapshot filenames support at most 9 step digits")
    repeat = vector(md["repeat"], 3, "repeat", integer)
    procs = vector(md["processors"], 3, "processors", integer)
    if procs[2] != 1:
        raise ValueError("This surface-growth workflow requires one z rank")
    thermo = vector(md["thermostat_z_A"], 2, "thermostat_z_A")
    freeze = number(md["freeze_zmax_A"], "freeze_zmax_A")
    if thermo[0] >= thermo[1] or freeze > thermo[0]:
        raise ValueError("Thermostat interval must be increasing and exclude the frozen band")
    fstep = integer(md["snapshot_interval_steps"], "snapshot_interval_steps")
    tstep = integer(md["thermostat_interval_steps"], "thermostat_interval_steps")
    capacity = integer(md["atom_capacity"], "atom_capacity")
    batch = integer(md["mlip_batch_size"], "mlip_batch_size", minimum=0)
    seed = integer(md["seed"], "seed", minimum=0)
    initial = resolve(config_path.parent, md["initial_xyz"])
    cell, atoms = read_xyz(initial)
    model = resolve(config_path.parent, md["model_path"])
    # The C++ configuration parser splits on whitespace and #.
    if re.search(r"\s|#", str(model)):
        raise ValueError("RXMD model paths cannot contain whitespace or #")
    family = md["model_family"]
    if family not in ("allegro", "nequip", "mace"):
        raise ValueError("Unknown MLIP model family")
    model_line = f"{family} {model.as_posix()}"
    if family == "nequip":
        md["model_layers"] = integer(md["model_layers"], "model_layers")
        model_line += " " + str(md["model_layers"])
    # Persist the validated values used to generate inputs, also when JSON
    # numbers were supplied as strings. Downstream time/atom checks use these.
    process.update(substrate_temperature_K=temp, oxygen_pressure_Pa=pressure,
                   laser_fluence_J_cm2=fluence, repetition_rate_Hz=hz)
    mapping.update(time_compression_factor=compression, atoms_per_pulse=dose,
                   insertion_interval_steps=interval, incident_energy_eV=energy, Sr_Ti_O_ratio=stoich)
    md.update(timestep_fs=dt, steps=nsteps, repeat=repeat, processors=procs,
              thermostat_z_A=thermo, freeze_zmax_A=freeze, snapshot_interval_steps=fstep,
              thermostat_interval_steps=tstep, atom_capacity=capacity, mlip_batch_size=batch, seed=seed)
    total_atoms = len(atoms) * math.prod(repeat)
    if math.prod(procs) > total_atoms:
        raise ValueError("More ranks than atoms")
    full, remaining = divmod(nsteps, period)
    inserted = full * dose + min(dose, (remaining + interval - 1) // interval)
    if capacity * math.prod(procs) < total_atoms + inserted:
        raise ValueError("Atom capacity is insufficient even before accounting for ghost atoms")
    notices = [
        "EXPLORATORY: oxygen pressure and laser fluence are metadata only; they do not alter forces or incoming species.",
        "Incident dose, monoenergetic normal incidence, and Sr/Ti/O atomic ratio are independent assumptions, not experimental calibration.",
        "Compressed pulse times change diffusion/oxidation kinetics; physical laboratory time is not simulated.",
        "RXMD currently uses periodic boundaries in z as well as x/y; this is not an open-vacuum gas reservoir.",
        "Growth restart does not restore pulse phase, deposition stoichiometry counters or growth RNG; use fresh runs.",
        "freeze_zmax zeros velocities after each step; it is not an exact fixed-position constraint.",
    ]
    if not model.is_file():
        notices.append("Model file is missing; prepare is allowed, but run-md will refuse to start.")
    if any(symbol not in ("Sr", "Ti", "O") for symbol, *_ in atoms):
        raise ValueError("This exploratory example supports an Sr/Ti/O substrate only")
    out = fresh_directory(output)
    (out / "DAT").mkdir()
    shutil.copyfile(initial, out / "initial.xyz")
    (out / "rxmdnn.in").write_text(model_line + "\n", encoding="utf-8")
    lines = ["mdmode 99", f"time {dt:.12g} {nsteps}", f"temperature {temp:.12g} 0.99 {tstep}",
             f"io_step {fstep} {min(fstep, 20)}", "io_type .true. .false. .false. .true.",
             "processors " + " ".join(map(str, procs)), "repeat " + " ".join(map(str, repeat)),
             "verlet_skin 0.4", "ghost_update_interval 8", "memory_headroom 0.75",
             f"atom_capacity {capacity}", "neighbor_capacity 0", "gpu_memory_fraction 0.90",
             f"mlip_batch_size {batch}", "CG_tol 1.d-6", "QEq 0 500 1.d-7 1", "exL 1.0 2.0",
             f"freeze_zmax {freeze:.12g}", f"growth_thermostat {temp:.12g} {thermo[0]:.12g} {thermo[1]:.12g}",
             f"deposition {interval} {energy:.12g} " + " ".join(map(str, stoich)),
             f"deposition_pulse {period} {dose}", f"growth_rng_seed {seed}"]
    (out / "rxmd.in").write_text("\n".join(lines) + "\n", encoding="utf-8")
    manifest = {"schema_version": 1, "configuration": cfg, "initial_sha256": fingerprint(initial),
                "model_path": str(model), "initial_atoms": total_atoms, "scheduled_insertions": inserted,
                "physical_pulse_period_s": 1 / hz, "md_pulse_period_steps": period,
                "md_pulse_period_fs": period * dt, "md_duration_fs": nsteps * dt,
                "notices": notices, "status": "prepared_not_simulated"}
    write_json(out / "manifest.json", manifest)
    return manifest


def execute(command, cwd, logname):
    command = [str(p) for p in command]
    write_json(Path(cwd) / (logname + ".command.json"), command)
    with (Path(cwd) / logname).open("w", encoding="utf-8") as log:
        result = subprocess.run(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}); see {Path(cwd) / logname}")


def run_md(run_dir, executable, launcher):
    run_dir = Path(run_dir).resolve()
    manifest = read_json(run_dir / "manifest.json")
    if manifest["status"] != "prepared_not_simulated" or any((run_dir / "DAT").iterdir()):
        raise ValueError("Use a fresh prepared run; existing MD output will not be overwritten")
    model = Path(manifest["model_path"])
    if not model.is_file():
        raise ValueError(f"Missing MLIP model: {model}")
    exe = Path(executable).resolve()
    if not exe.is_file():
        raise ValueError(f"Missing RXMD executable: {exe}")
    ranks = math.prod(manifest["configuration"]["md"]["processors"])
    if launcher == "none" and ranks != 1:
        raise ValueError("Multiple ranks require --launcher mpiexec or srun")
    if launcher == "srun" and int(os.environ.get("SLURM_NTASKS", ranks)) != ranks:
        raise ValueError("SLURM_NTASKS must equal the product of md.processors")
    cmd = [] if launcher == "none" else [launcher, "-n", str(ranks)]
    manifest.update(status="running", model_sha256=fingerprint(model), executable_sha256=fingerprint(exe))
    manifest["executed_inputs_sha256"] = {name: fingerprint(run_dir / name)
                                          for name in ("rxmd.in", "rxmdnn.in", "initial.xyz")}
    write_json(run_dir / "manifest.json", manifest)
    try:
        execute(cmd + [exe, "--run_from_xyz", "initial.xyz"], run_dir, "md.log")
        if "rxmd has finished successfully" not in (run_dir / "md.log").read_text(errors="replace"):
            raise RuntimeError("RXMD did not report successful completion; see md.log")
        frames = sorted((run_dir / "DAT").glob("*.xyz"))
        if not frames:
            raise RuntimeError("No XYZ snapshots were produced")
        for path in frames:
            read_xyz(path)
        final_step = manifest["configuration"]["md"]["steps"]
        final = [p for p in frames if p.stem.isdigit() and int(p.stem) == final_step]
        if len(final) != 1:
            raise RuntimeError("Missing final-step snapshot; rebuild RXMD with the corrected XYZ output")
        _, final_atoms = read_xyz(final[0])
        expected = manifest["initial_atoms"] + manifest["scheduled_insertions"]
        if len(final_atoms) != expected:
            raise RuntimeError(f"Final atom count {len(final_atoms)} differs from scheduled {expected}")
        manifest["status"] = "md_complete"
    except Exception:
        manifest["status"] = "md_failed"
        raise
    finally:
        write_json(run_dir / "manifest.json", manifest)
    return {"status": manifest["status"], "frames": len(frames), "final_atoms": len(final_atoms)}
