"""Propose MD inputs with Ax and register externally evaluated Q/PV scores."""
import argparse
import json
from pathlib import Path
import tarfile

from filelock import FileLock

from . import __version__
from .io import atomic_json, read_json, require_result_files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--workspace", type=Path, default=Path("runs/sto-ax"))
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("init")
    p.add_argument("--results", type=Path, required=True)
    p.add_argument("--space", type=Path, default=Path(__file__).with_name("default-space.json"))
    p.add_argument("--template", type=Path, help="Optional legacy CARC workflow archive")
    commands.add_parser("next")
    commands.add_parser("status")
    p = commands.add_parser("dashboard", help="Open the read-only local trial viewer")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--open", action="store_true", help="Open the dashboard in your browser")
    p = commands.add_parser("complete")
    p.add_argument("--trial", type=int, required=True)
    p.add_argument("--results", type=Path, required=True)
    p = commands.add_parser("fail")
    p.add_argument("--trial", type=int, required=True)
    p.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "dashboard":
            from .dashboard import serve
            serve(args.workspace, args.port, args.open)
            return 0
        if args.command in ("init", "complete"):
            require_result_files(args.results.resolve())
        workspace = args.workspace.resolve()
        if args.command != "init" and not (workspace / "client.json").is_file():
            raise FileNotFoundError(f"No Ax experiment at {workspace}; initialize from completed baseline results first")
        workspace.parent.mkdir(parents=True, exist_ok=True)
        from . import workflow as bo
        bo.torch.set_num_threads(2)
        with FileLock(str(workspace) + ".lock", timeout=10):
            if args.command == "init":
                result = bo.initialize(workspace, args.results.resolve(), args.space, args.template)
            else:
                metadata = read_json(workspace / "experiment.json")
                client = bo.Client.load_from_json_file(filepath=str(workspace / "client.json"))
                if args.command == "next":
                    result = bo.next_candidate(client, workspace, metadata)
                elif args.command == "complete":
                    result = bo.complete_candidate(client, workspace, metadata, args.trial, args.results.resolve())
                elif args.command == "fail":
                    row = bo.find_trial(client, args.trial)
                    if row["trial_status"] != "RUNNING":
                        raise ValueError(f"Trial {args.trial} is {row['trial_status']}")
                    if not args.reason.strip():
                        raise ValueError("A non-empty failure reason is required")
                    result = {"trial_index": args.trial, "status": "FAILED", "reason": args.reason}
                    folder = workspace / "trials" / f"trial-{args.trial:03d}"
                    folder.mkdir(parents=True, exist_ok=True)
                    atomic_json(folder / "failure.json", result)
                    client.mark_trial_failed(trial_index=args.trial)
                    bo.save_client(client, workspace)
                else:
                    result = {"trials": bo.trial_rows(client)}
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError) as error:
        parser.exit(1, f"ERROR: {error}\n")
