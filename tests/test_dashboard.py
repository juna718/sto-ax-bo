"""Verify saved-score decoding, state isolation, and live dashboard updates."""
from copy import deepcopy
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sto_ax_bo.dashboard import make_handler, read_state, serve, summarize_client


def data(q, pv):
    return {"df": {"__type": "DataFrame", "value": json.dumps({
        "metric_name": {"0": "quality_score", "1": "phase_velocity_score"},
        "mean": {"0": q, "1": pv}})}}


def fixtures():
    trials = {str(i): {"status": {"name": status}, "generator_run": {
        "arms": [{"name": f"{i}_0", "parameters": {
            "substrate_temperature_K": 973.15 + i, "incident_energy_eV": 2.0 + i / 10}}],
        "generation_node_name": "Sobol" if i else None}}
        for i, status in enumerate(("COMPLETED", "RUNNING", "FAILED"))}
    return {"experiment": {"name": "test-only", "trials": trials, "data_by_trial": {
        "0": {"__type": "OrderedDict", "value": [[1, data(1.4, 1.7)]]}}}}, {
        "space": {"temperature_bounds_K": [923.15, 1023.15], "incident_energy_bounds_eV": [1, 3]},
        "baseline_process": {"process": {"substrate_temperature_K": 973.15},
                             "mapping": {"incident_energy_eV": 2}, "md": {"steps": 20000}},
        "baseline_scores": {"profile_status": "illustrative_not_converged"}}


class DashboardTests(unittest.TestCase):
    def test_metrics_and_pending_are_distinct(self):
        client, _ = fixtures()
        client["experiment"]["data_by_trial"]["0"]["value"].append([2, data(0, 2.4)])
        rows = summarize_client(client)
        self.assertEqual(rows[0]["quality_score"], 0)  # A zero is a real score.
        self.assertEqual(rows[0]["phase_velocity_score"], 2.4)
        self.assertIsNone(rows[1]["quality_score"])
        self.assertEqual(rows[1]["trial_status"], "RUNNING")
        self.assertEqual(rows[2]["trial_status"], "FAILED")

    def test_unsupported_metrics_fail_visibly(self):
        client, _ = fixtures()
        client["experiment"]["data_by_trial"]["0"]["value"][0][1]["df"]["value"] = "{}"
        with self.assertRaises(ValueError):
            summarize_client(client)

    def test_dataframe_formats_and_nonfinite_scores(self):
        client, _ = fixtures()
        frame = client["experiment"]["data_by_trial"]["0"]["value"][0][1]["df"]
        for value in (
            {"columns": ["metric_name", "mean"], "data": [["quality_score", 0], ["phase_velocity_score", None]]},
            [{"metric_name": "quality_score", "mean": 0}, {"metric_name": "phase_velocity_score", "mean": None}],
        ):
            frame["value"] = json.dumps(value)
            row = summarize_client(client)[0]
            self.assertEqual(row["quality_score"], 0)
            self.assertIsNone(row["phase_velocity_score"])
        for value in (float("nan"), float("inf"), True):
            frame["value"] = json.dumps([{"metric_name": "quality_score", "mean": value}])
            self.assertIsNone(summarize_client(client)[0]["quality_score"])

    def test_existing_server_requires_matching_workspace(self):
        client, metadata = fixtures()
        with tempfile.TemporaryDirectory() as temporary:
            first = Path(temporary) / "first"
            second = Path(temporary) / "second"
            for workspace in (first, second):
                workspace.mkdir()
                for name, value in (("client", client), ("experiment", metadata)):
                    (workspace / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(first.resolve()))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                with patch("sto_ax_bo.dashboard.webbrowser.open") as browser:
                    serve(first, server.server_port, open_browser=True)
                    browser.assert_called_once_with(f"http://127.0.0.1:{server.server_port}")
                with self.assertRaisesRegex(RuntimeError, "different workspace"):
                    serve(second, server.server_port)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=5)

    def test_http_refresh_and_read_only_inputs(self):
        client, metadata = fixtures()
        baseline_before = deepcopy(metadata)
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, value in (("client", client), ("experiment", metadata)):
                (workspace / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
            original = {p.name: p.read_bytes() for p in workspace.iterdir()}
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(workspace))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            url = f"http://127.0.0.1:{server.server_port}"
            try:
                with urlopen(url + "/") as response:
                    html = response.read().decode("utf-8")
                    self.assertIn("SrTiO₃ growth trials", html)
                    self.assertIn("Export CSV", html)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                with urlopen(url + "/api/state") as response:
                    state = json.load(response)
                self.assertEqual(state["trials"][1]["input"]["process"]["substrate_temperature_K"], 974.15)
                self.assertEqual(state["trials"][0]["input"]["process"]["substrate_temperature_K"], 973.15)
                self.assertFalse(state["carc_status_connected"])
                self.assertEqual(original, {p.name: p.read_bytes() for p in workspace.iterdir()})
                self.assertEqual(metadata, baseline_before)
                with self.assertRaises(HTTPError) as error:
                    urlopen(url + "/client.json")
                self.assertEqual(error.exception.code, 404)
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(url + "/api/state", data=b"{}", method="POST"))
                self.assertEqual(error.exception.code, 501)
                self.assertEqual(original, {p.name: p.read_bytes() for p in workspace.iterdir()})
                client["experiment"]["trials"]["1"]["status"]["name"] = "COMPLETED"
                client["experiment"]["data_by_trial"]["1"] = {"__type": "OrderedDict", "value": [[3, data(2.1, 3.2)]]}
                (workspace / "client.json").write_text(json.dumps(client), encoding="utf-8")
                with urlopen(url + "/api/state") as response:
                    updated = json.load(response)
                self.assertEqual(updated["trials"][1]["quality_score"], 2.1)
                self.assertEqual(updated["trials"][1]["trial_status"], "COMPLETED")
                (workspace / "client.json").write_text("incomplete", encoding="utf-8")
                with self.assertRaises(HTTPError) as error:
                    urlopen(url + "/api/state")
                self.assertEqual(error.exception.code, 503)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
