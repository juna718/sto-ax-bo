"""Read-only, standard-library dashboard for the saved local Ax experiment."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import socket
import threading
from urllib.parse import urlsplit
from urllib.request import urlopen
import webbrowser


HERE = Path(__file__).resolve().parent
DEFAULT_WORKSPACE = Path("runs/sto-ax")
METRICS = ("quality_score", "phase_velocity_score")


class DashboardServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR otherwise allows two live listeners on the same port.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def finite_number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def metric_records(dataframe):
    """Decode Ax's saved DataFrame, without importing or deserializing Ax objects."""
    value = dataframe.get("value")
    table = json.loads(value) if isinstance(value, str) else value
    if isinstance(table, list):
        return table
    if isinstance(table, dict) and "columns" in table and "data" in table:
        return [dict(zip(table["columns"], row)) for row in table["data"]]
    if isinstance(table, dict) and "metric_name" in table and "mean" in table:
        return [{name: column.get(index) for name, column in table.items() if isinstance(column, dict)}
                for index in table["metric_name"]]
    raise ValueError("Unsupported saved Ax metric format; refusing to display incomplete scores.")


def summarize_client(client):
    experiment = client["experiment"]
    metrics = {}
    for trial_index, history in experiment.get("data_by_trial", {}).items():
        if history.get("__type") != "OrderedDict":
            raise ValueError("Unsupported Ax data history format.")
        values = metrics.setdefault(int(trial_index), {})
        for _, data in sorted(history["value"], key=lambda pair: pair[0]):
            for row in metric_records(data["df"]):
                name = row.get("metric_name")
                if name in METRICS:
                    values[name] = finite_number(row.get("mean"))
    rows = []
    for index, trial in sorted(experiment["trials"].items(), key=lambda item: int(item[0])):
        generator = trial.get("generator_run") or {}
        arms = generator.get("arms", [])
        if len(arms) != 1:
            raise ValueError(f"Trial {index} is not a single-arm trial supported by this workflow.")
        arm = arms[0]
        status = trial["status"]
        status = status["name"] if isinstance(status, dict) else status
        row = {"trial_index": int(index), "arm_name": arm.get("name"),
               "trial_status": status, "generation_node": generator.get("generation_node_name") or generator.get("generator_key") or "Imported",
               **arm["parameters"], **{name: metrics.get(int(index), {}).get(name) for name in METRICS}}
        rows.append(row)
    return rows


def read_state(workspace):
    workspace = Path(workspace).resolve()
    client = read_json(workspace / "client.json")
    metadata = read_json(workspace / "experiment.json")
    rows = summarize_client(client)
    for row in rows:
        index = row["trial_index"]
        saved = client["experiment"]["trials"][str(index)]
        process = deepcopy(metadata["baseline_process"])
        process["process"]["substrate_temperature_K"] = row["substrate_temperature_K"]
        process["mapping"]["incident_energy_eV"] = row["incident_energy_eV"]
        row["input"] = process
        row["input_source"] = "Saved experiment configuration + Ax trial parameters"
        row["created_at"] = (saved.get("time_created") or {}).get("value")
        row["completed_at"] = (saved.get("time_completed") or {}).get("value")
        row["failure_reason"] = saved.get("status_reason")
        failure = workspace / "trials" / f"trial-{index:03d}" / "failure.json"
        try:
            row["failure_reason"] = read_json(failure).get("reason") or row["failure_reason"]
        except FileNotFoundError:
            pass
        except (PermissionError, json.JSONDecodeError):
            row["failure_reason"] = row["failure_reason"] or "Failure details are currently unreadable."
        row["carc_status"] = "NOT_SYNCED"
    space = metadata["space"]
    return {"schema_version": 1, "experiment": client["experiment"]["name"],
            "workspace": str(workspace), "refreshed_at": datetime.now(timezone.utc).isoformat(),
            "saved_at": datetime.fromtimestamp((workspace / "client.json").stat().st_mtime, timezone.utc).isoformat(),
            "space": space, "trials": rows, "baseline_process": metadata["baseline_process"],
            "profile_status": metadata["baseline_scores"].get("profile_status", "unknown"),
            "carc_status_connected": False}


def make_handler(workspace):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path).path
            try:
                if route == "/":
                    body = (HERE / "ax_dashboard.html").read_bytes()
                    content_type = "text/html; charset=utf-8"
                elif route == "/api/state":
                    body = json.dumps(read_state(workspace), allow_nan=False).encode()
                    content_type = "application/json; charset=utf-8"
                elif route == "/health":
                    body = json.dumps({"app": "sto-ax-dashboard", "workspace": str(workspace)}).encode()
                    content_type = "application/json; charset=utf-8"
                elif route == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
            except (OSError, ValueError, KeyError, TypeError) as error:
                body = json.dumps({"error": str(error)}).encode()
                content_type = "application/json; charset=utf-8"
                self.send_response(503)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def serve(workspace, port=8766, open_browser=False):
    """Serve the existing viewer without importing Ax or changing its workspace."""
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    workspace = Path(workspace).resolve()
    read_state(workspace)  # Report access/configuration errors before starting a server.
    url = f"http://127.0.0.1:{port}"
    try:
        server = DashboardServer(("127.0.0.1", port), make_handler(workspace))
    except OSError:
        try:
            with urlopen(url + "/health", timeout=2) as response:
                existing = json.load(response)
        except Exception:
            raise RuntimeError(f"Port {port} is unavailable. Use --port with another port.") from None
        if existing != {"app": "sto-ax-dashboard", "workspace": str(workspace)}:
            raise RuntimeError("This port serves a different workspace or application. Choose another port.")
        if open_browser:
            webbrowser.open(url)
        return
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    print(f"Ax dashboard: {url} (read-only; Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--open", action="store_true", help="Open the dashboard in your browser")
    args = parser.parse_args(argv)
    try:
        serve(args.workspace, args.port, args.open)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        parser.exit(1, f"ERROR: {error}\n")


if __name__ == "__main__":
    main()
