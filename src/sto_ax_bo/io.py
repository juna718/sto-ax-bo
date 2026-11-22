"""Result contracts and atomic local state files."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re

PARAMETERS = ("substrate_temperature_K", "incident_energy_eV")
METRICS = ("quality_score", "phase_velocity_score")
SCORING_SETTINGS = (
    "samples", "md_step_interval", "sample_interval_fs", "md_time_range_fs",
    "glancing_deg", "beam", "electron_energy_keV", "azimuth_deg", "profile_sha256",
    "score_functions_sha256", "pelt_penalty", "pelt_min_size_frames", "pelt_jump",
    "smoothing_window_frames", "detrend_window_frames", "swt_wavelet", "swt_level",
    "phase_spline_half_window_frames",
)
MODEL_SETTINGS = ("model_sha256", "executable_sha256", "initial_sha256")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def fingerprint(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + ".pending")
    pending.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(pending, path)


def finite_metrics(scores):
    return all(type(scores.get(name)) in (int, float) and math.isfinite(scores[name])
               and scores[name] >= 0 for name in METRICS)


def require_result_files(folder):
    names = ("scores.json", "process20k.json", "manifest.json", "profile.json", "intensities.csv")
    missing = [name for name in names if not (folder / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing evaluation results in {folder}: {', '.join(missing)}. "
                                "Submit the MD and CPU scoring jobs, then download and extract their "
                                "result archive before running complete. Uploading inputs does not evaluate a trial.")


def read_results(folder):
    folder = Path(folder)
    require_result_files(folder)
    result = {name: read_json(folder / f"{name}.json") for name in ("scores", "process20k", "manifest", "profile")}
    scores, manifest, profile = result["scores"], result["manifest"], result["profile"]
    if manifest["status"] != "md_complete" or manifest["configuration"] != result["process20k"]:
        raise ValueError("Expected completed MD with a matching process20k.json")
    md = result["process20k"]["md"]
    if (md["steps"], md["timestep_fs"], md["snapshot_interval_steps"]) != (20000, 1, 20):
        raise ValueError("This experiment requires 20,000 MD steps, dt=1 fs and snapshots every 20 steps")
    for name in SCORING_SETTINGS:
        if name not in scores or scores[name] is None:
            raise ValueError(f"Missing scoring provenance: {name}")
    for name in MODEL_SETTINGS:
        if not re.fullmatch(r"[0-9a-f]{64}", manifest.get(name, "")):
            raise ValueError(f"Missing/invalid MD provenance: {name}")
    for name in ("profile_sha256", "score_functions_sha256", "intensities_sha256"):
        if not re.fullmatch(r"[0-9a-f]{64}", scores.get(name, "")):
            raise ValueError(f"Missing/invalid score provenance: {name}")
    for name, key in (("intensities.csv", "intensities_sha256"), ("profile.json", "profile_sha256")):
        if fingerprint(folder / name) != scores[key]:
            raise ValueError(f"Result hash mismatch for {name}")
    grid = (scores["samples"], scores["md_step_interval"], scores["sample_interval_fs"],
            scores["md_time_range_fs"], scores["glancing_deg"], scores["beam"])
    if grid != (1001, 20, 20, [0, 20000], 1.5, [0, 0]):
        raise ValueError("Expected all 1,001 samples of the 20 ps, 1.5 degree specular evaluation")
    if profile["mode"] != "RHEED" or scores["electron_energy_keV"] != profile["beam"]["energy_keV"] or scores["azimuth_deg"] != profile["beam"]["azimuth_deg"]:
        raise ValueError("Score geometry differs from the electron RHEED profile")
    selected = set()
    with (folder / "intensities.csv").open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            if (int(row["IH"]), int(row["IK"])) != (0, 0) or float(row["glancing_deg"]) != 1.5:
                continue
            step = int(row["frame"])
            value = float(row["raw_intensity"])
            if step in selected or step not in range(0, 20001, 20) or float(row["md_time_fs"]) != step or not math.isfinite(value) or value < 0:
                raise ValueError("Invalid, duplicate, or mistimed specular sample")
            selected.add(step)
    if selected != set(range(0, 20001, 20)):
        raise ValueError("The specular trace is missing samples")
    for name in METRICS:
        value = scores.get(name)
        if value is None:
            if not scores.get(name + "_undefined_reason"):
                raise ValueError(f"Undefined {name} requires a reason")
        elif type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid objective value: {name}")
    expected_status = "scores_computed" if finite_metrics(scores) else "completed_with_undefined_score"
    if scores.get("status") != expected_status:
        raise ValueError("Score status is inconsistent with the reported objectives")
    return result
