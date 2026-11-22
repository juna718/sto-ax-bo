"""Freeze CPU/GPU evaluation scripts and export one executable trial bundle."""
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tarfile

from .io import METRICS, MODEL_SETTINGS, PARAMETERS, atomic_json, fingerprint, read_json


def add_bytes(archive, name, data):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mode = 0o755 if name.endswith(".sh") else 0o644
    archive.addfile(member, io.BytesIO(data))


def build_template(output, baseline):
    with tarfile.open(output, "w:gz") as archive:
        for path in sorted(Path(__file__).with_name("templates").iterdir()):
            if path.is_file() and path.suffix in (".py", ".sh", ".slurm"):
                add_bytes(archive, path.name, path.read_bytes())
        for name, value in (
            ("process.example.json", baseline["process20k"]),
            ("rheed.example.json", baseline["profile"]),
            ("expected-md.json", {key: baseline["manifest"][key] for key in MODEL_SETTINGS}),
            ("scoring-contract.json", {"score_functions_sha256": baseline["scores"]["score_functions_sha256"]}),
        ):
            add_bytes(archive, name, (json.dumps(value, indent=2) + "\n").encode())


def checked_members(archive):
    names = set()
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or "\\" in member.name or ":" in member.name or not (member.isfile() or member.isdir()):
            raise ValueError(f"Unsafe or unsupported archive member: {member.name}")
        if str(path) in names:
            raise ValueError(f"Duplicate archive member: {member.name}")
        names.add(str(path))
        yield member


def validate_template(path, baseline):
    with tarfile.open(path) as archive:
        list(checked_members(archive))
        profile = json.load(archive.extractfile("rheed.example.json"))
        archive.getmember("process.example.json")
        if "notebook_scores.py" in archive.getnames():
            checksum = hashlib.sha256(archive.extractfile("notebook_scores.py").read()).hexdigest()
        else:
            checksum = json.load(archive.extractfile("scoring-contract.json"))["score_functions_sha256"]
    if profile != baseline["profile"] or checksum != baseline["scores"]["score_functions_sha256"]:
        raise ValueError("Template diffraction/scoring settings differ from the baseline")


def export_candidate(workspace, metadata, row):
    index = int(row["trial_index"])
    parameters = {name: float(row[name]) for name in PARAMETERS}
    process = deepcopy(metadata["baseline_process"])
    process["process"][PARAMETERS[0]] = parameters[PARAMETERS[0]]
    process["mapping"][PARAMETERS[1]] = parameters[PARAMETERS[1]]
    folder = workspace / "trials" / f"trial-{index:03d}"
    folder.mkdir(parents=True, exist_ok=True)
    process_path = folder / "process.example.json"
    if process_path.exists() and read_json(process_path) != process:
        raise ValueError(f"Candidate input was changed: {process_path}")
    template = workspace / "workflow-template.tar.gz"
    if fingerprint(template) != metadata["template_sha256"]:
        raise ValueError("The frozen workflow template changed")
    bundle = folder / f"sto-ax-trial-{index:03d}.tar.gz"
    proposal = {"trial_index": index, "parameters": parameters,
                "generation_node": row.get("generation_node"),
                "objectives": {name: "maximize" for name in METRICS},
                "process_file": str(process_path), "bundle": str(bundle)}
    previous = read_json(folder / "proposal.json") if (folder / "proposal.json").is_file() else None
    if bundle.exists():
        # Read legacy exports without rewriting their proposal or tarball.
        if previous is None or any(previous.get(k) != v for k, v in proposal.items()):
            raise ValueError("The saved proposal does not match this pending trial")
        if previous.get("bundle_sha256") and previous["bundle_sha256"] != fingerprint(bundle):
            raise ValueError("The pending trial bundle was modified")
        return previous
    atomic_json(process_path, process)
    temporary = bundle.with_suffix(".pending")
    with tarfile.open(template) as source, tarfile.open(temporary, "w:gz") as target:
        for member in checked_members(source):
            if member.name == "process.example.json":
                add_bytes(target, member.name, process_path.read_bytes())
            else:
                target.addfile(member, source.extractfile(member) if member.isfile() else None)
        add_bytes(target, "ax_trial.json", json.dumps(proposal, indent=2).encode())
    os.replace(temporary, bundle)
    proposal["bundle_sha256"] = fingerprint(bundle)
    atomic_json(folder / "proposal.json", proposal)
    return proposal
