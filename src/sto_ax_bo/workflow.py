"""Ax 1.3.1 persistent ask/tell orchestration, adapted 2026-11-21."""
from copy import deepcopy
from importlib.metadata import version
import os
from pathlib import Path
import shutil
import tempfile

import torch
from ax.api.client import Client
from ax.api.configs import RangeParameterConfig

from .io import (PARAMETERS, METRICS, SCORING_SETTINGS, MODEL_SETTINGS, atomic_json,
                 fingerprint, finite_metrics, read_json, read_results)
from .bundles import build_template, export_candidate, validate_template

def find_trial(client, index):
    for row in trial_rows(client):
        if row["trial_index"] == index:
            return row
    raise ValueError(f"Unknown trial index: {index}")


def initialize(workspace, results, space_path, template=None):
    workspace, results = Path(workspace), Path(results)
    if workspace.exists():
        raise FileExistsError(f"Experiment already exists: {workspace}. Use next or status.")
    baseline = read_results(results)
    if not finite_metrics(baseline["scores"]):
        raise ValueError("Both baseline objectives must be finite")
    space = read_json(space_path)
    if space["objectives"] != list(METRICS):
        raise ValueError("This experiment maximizes Q and PV together")
    import math
    bounds = (space["temperature_bounds_K"], space["incident_energy_bounds_eV"])
    parameters = parameters_from_process(baseline["process20k"])
    for name, limits in zip(PARAMETERS, bounds):
        if len(limits) != 2 or any(type(x) not in (int, float) or not math.isfinite(x) for x in limits) or not 0 < limits[0] < limits[1]:
            raise ValueError(f"Invalid search bounds for {name}")
        if not limits[0] <= parameters[name] <= limits[1]:
            raise ValueError(f"Baseline {name} lies outside the search bounds")
    for name, minimum in (("initialization_budget", 2), ("random_seed", 0)):
        if type(space[name]) is not int or space[name] < minimum:
            raise ValueError(f"Invalid {name}")
    workspace.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=workspace.name + "-initializing-", dir=workspace.parent) as staging:
        staging = Path(staging)
        destination = staging / "workflow-template.tar.gz"
        if template is None:
            build_template(destination, baseline)
        else:
            shutil.copyfile(template, destination)
        validate_template(destination, baseline)
        client = Client(random_seed=space["random_seed"])
        client.configure_experiment(name=space["name"], parameters=[
            RangeParameterConfig(name=name, parameter_type="float", bounds=tuple(limits))
            for name, limits in zip(PARAMETERS, bounds)])
        client.configure_optimization(objective=", ".join(METRICS))
        index = client.attach_trial(parameters=parameters, arm_name="completed_md_baseline")
        client.complete_trial(trial_index=index, raw_data={name: baseline["scores"][name] for name in METRICS})
        client.configure_generation_strategy(
            method="fast", initialization_budget=space["initialization_budget"],
            min_observed_initialization_trials=space["initialization_budget"],
            initialize_with_center=False, use_existing_trials_for_initialization=True,
            initialization_random_seed=space["random_seed"], allow_exceeding_initialization_budget=True,
            torch_device="cpu")
        metadata = {"space": space, "baseline_process": baseline["process20k"],
                    "baseline_scores": baseline["scores"], "baseline_manifest": baseline["manifest"],
                    "template_sha256": fingerprint(destination),
                    "versions": {name: version(name) for name in ("ax-platform", "botorch", "torch")}}
        atomic_json(staging / "experiment.json", metadata)
        save_client(client, staging)
        os.replace(staging, workspace)
    return {"workspace": str(workspace), "trials": trial_rows(client), "search_space": space}

def save_client(client, workspace):
    temporary = workspace / "client.pending.json"
    client.save_to_json_file(filepath=str(temporary))
    os.replace(temporary, workspace / "client.json")


def trial_rows(client):
    frame = client.summarize()
    return frame.astype(object).where(frame.notna(), None).to_dict(orient="records")


def parameters_from_process(process):
    return {PARAMETERS[0]: float(process["process"][PARAMETERS[0]]),
            PARAMETERS[1]: float(process["mapping"][PARAMETERS[1]])}


def process_for_trial(metadata, parameters):
    process = deepcopy(metadata["baseline_process"])
    process["process"][PARAMETERS[0]] = float(parameters[PARAMETERS[0]])
    process["mapping"][PARAMETERS[1]] = float(parameters[PARAMETERS[1]])
    return process


def next_candidate(client, workspace, metadata):
    rows = trial_rows(client)
    pending = [row for row in rows if row["trial_status"] == "RUNNING"]
    if len(pending) > 1:
        raise ValueError("Multiple trials are pending. Complete them before requesting another candidate.")
    if not pending:
        generated = client.get_next_trials(max_trials=1)
        if len(generated) != 1:
            raise RuntimeError("Ax did not generate a candidate")
        save_client(client, workspace)
        index = next(iter(generated))
        pending = [row for row in trial_rows(client) if row["trial_index"] == index]
    proposal = export_candidate(workspace, metadata, pending[0])
    return {**proposal, "evaluation_status": "awaiting_external_results",
            "next_action": "Run this trial on CARC and register its downloaded scores with complete."}


def complete_candidate(client, workspace, metadata, index, folder):
    result = read_results(folder)
    row = find_trial(client, index)
    expected = process_for_trial(metadata, {name: row[name] for name in PARAMETERS})
    if result["process20k"] != expected:
        raise ValueError("The executed MD inputs do not match this Ax trial")
    for name in SCORING_SETTINGS:
        if result["scores"][name] != metadata["baseline_scores"][name]:
            raise ValueError(f"Scoring setting changed: {name}")
    for name in MODEL_SETTINGS:
        if result["manifest"][name] != metadata["baseline_manifest"][name]:
            raise ValueError(f"Model, executable, or initial structure changed: {name}")
    receipt_path = workspace / "trials" / f"trial-{index:03d}" / "result.json"
    receipt = {"scores": result["scores"], "manifest": result["manifest"]}
    if receipt_path.exists() and read_json(receipt_path) != receipt:
        raise ValueError("Different results have already been attached to this trial")
    if row["trial_status"] != "RUNNING":
        if receipt_path.exists():
            return {"trial_index": index, "status": row["trial_status"], "already_recorded": True}
        raise ValueError(f"Trial {index} is {row['trial_status']}")
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(receipt_path, receipt)
    if finite_metrics(result["scores"]):
        client.complete_trial(trial_index=index, raw_data={name: result["scores"][name] for name in METRICS})
        status = "COMPLETED"
    else:
        client.mark_trial_failed(trial_index=index)
        status = "FAILED_UNDEFINED_SCORE"
    save_client(client, workspace)
    return {"trial_index": index, "status": status,
            "scores": {name: result["scores"].get(name) for name in METRICS}}
