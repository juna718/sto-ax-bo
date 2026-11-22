"""Evaluate one proposed process with the already compiled A40 RXMD model."""
from pathlib import Path
import sys

from rxmd_adapter import fingerprint, prepare, read_json, run_md, write_json


def main():
    executable = Path(sys.argv[1]).resolve()
    config = read_json("process.example.json")
    expected = read_json("expected-md.json")
    md = config["md"]
    if (md["steps"], md["timestep_fs"], md["snapshot_interval_steps"]) != (20000, 1, 20):
        raise SystemExit("Expected the fixed 20,000-step, 1 fs, 20-step snapshot protocol")
    for key, path in (("initial_sha256", md["initial_xyz"]), ("model_sha256", md["model_path"]),
                      ("executable_sha256", executable)):
        if fingerprint(path) != expected[key]:
            raise SystemExit(f"Baseline input checksum changed: {key}")
    import torch
    if not torch.cuda.is_available() or "A40" not in torch.cuda.get_device_name(0) or torch.cuda.get_device_capability(0) != (8, 6):
        raise SystemExit("This evaluation wrapper requires an A40 and its compatible compiled model")
    write_json("process20k.json", config)
    prepare("process20k.json", "md")
    result = run_md("md", executable, "none")
    expected_files = {f"{step:09d}.xyz" for step in range(0, 20001, 20)}
    if {p.name for p in Path("md/DAT").glob("*.xyz")} != expected_files:
        raise SystemExit("RXMD did not produce the complete 1,001-frame grid")
    print(result, flush=True)


if __name__ == "__main__":
    main()
