"""Synthetic evaluations only; these tests do not simulate MD or certify scores."""
from copy import deepcopy
import csv
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

from sto_ax_bo import workflow as bo
from sto_ax_bo.bundles import checked_members
from sto_ax_bo.io import SCORING_SETTINGS, atomic_json, fingerprint, read_json, read_results


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        bo.torch.set_num_threads(2)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.results = self.root / "synthetic-results"
        self.results.mkdir()
        profile = {"mode": "RHEED", "validation_status": "synthetic_test_fixture",
                   "beam": {"energy_keV": 15, "azimuth_deg": 0}}
        atomic_json(self.results / "profile.json", profile)
        with (self.results / "intensities.csv").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["frame", "md_time_fs", "glancing_deg", "IH", "IK", "raw_intensity"])
            writer.writerows([[step, step, 1.5, 0, 0, .2] for step in range(0, 20001, 20)])
        process = {"process": {"substrate_temperature_K": 973.15, "oxygen_pressure_Pa": 10},
                   "mapping": {"incident_energy_eV": 2, "atoms_per_pulse": 10},
                   "md": {"steps": 20000, "timestep_fs": 1, "snapshot_interval_steps": 20, "seed": 7}}
        manifest = {"status": "md_complete", "configuration": process,
                    "model_sha256": "1"*64, "executable_sha256": "2"*64, "initial_sha256": "3"*64}
        scores = {name: 1 for name in SCORING_SETTINGS}
        scores.update(status="scores_computed", quality_score=1.4, phase_velocity_score=1.7,
                      samples=1001, md_step_interval=20, sample_interval_fs=20, md_time_range_fs=[0,20000],
                      glancing_deg=1.5, beam=[0,0], electron_energy_keV=15, azimuth_deg=0,
                      intensities_sha256=fingerprint(self.results / "intensities.csv"),
                      profile_sha256=fingerprint(self.results / "profile.json"), score_functions_sha256="4"*64)
        for name,value in (("process20k",process),("manifest",manifest),("scores",scores)):
            atomic_json(self.results / f"{name}.json",value)
        self.workspace = self.root / "experiment"
        self.space = Path(bo.__file__).with_name("default-space.json")

    def init(self):
        bo.initialize(self.workspace, self.results, self.space)
        self.metadata = read_json(self.workspace / "experiment.json")
        self.client = bo.Client.load_from_json_file(filepath=str(self.workspace / "client.json"))

    def evaluation(self, proposal, undefined=False):
        process = bo.process_for_trial(self.metadata, proposal["parameters"])
        manifest = deepcopy(self.metadata["baseline_manifest"])
        manifest["configuration"] = process
        scores = deepcopy(self.metadata["baseline_scores"])
        t = (proposal["parameters"]["substrate_temperature_K"]-973.15)/50
        e = proposal["parameters"]["incident_energy_eV"]-2
        # Arbitrary synthetic response functions, unrelated to real growth quality.
        scores.update(quality_score=1.4+.15*t-.12*e**2, phase_velocity_score=1.7-.1*t+.18*e)
        if undefined:
            scores.update(status="completed_with_undefined_score", quality_score=None,
                          quality_score_undefined_reason="synthetic undefined-score case")
        for name,value in (("process20k",process),("manifest",manifest),("scores",scores)):
            atomic_json(self.results / f"{name}.json",value)

    def test_pending_reuse_bundle_contents_and_persistence(self):
        self.init()
        proposal = bo.next_candidate(self.client,self.workspace,self.metadata)
        checksum = fingerprint(self.workspace / "client.json")
        restored = bo.Client.load_from_json_file(filepath=str(self.workspace / "client.json"))
        self.assertEqual(bo.next_candidate(restored,self.workspace,self.metadata),proposal)
        self.assertEqual(fingerprint(self.workspace / "client.json"),checksum)
        self.assertEqual(proposal["generation_node"],"Sobol")
        with tarfile.open(proposal["bundle"]) as archive:
            import json
            process = json.load(archive.extractfile("process.example.json"))
            self.assertEqual(process,bo.process_for_trial(self.metadata,proposal["parameters"]))
            self.assertIn("cpu.slurm",archive.getnames())
            self.assertIn("rxmd_adapter.py",archive.getnames())
            cpu = archive.extractfile("cpu.slurm").read().decode()
            self.assertIn("-m sto_str_qpv run",cpu)
        Path(proposal["bundle"]).write_bytes(b"corrupt bundle")
        with self.assertRaisesRegex(ValueError,"bundle was modified"):
            bo.next_candidate(restored,self.workspace,self.metadata)

    def test_reject_wrong_inputs_and_changed_model_then_idempotent_completion(self):
        self.init()
        p = bo.next_candidate(self.client,self.workspace,self.metadata)
        with self.assertRaisesRegex(ValueError,"inputs do not match"):
            bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)
        self.evaluation(p)
        manifest = read_json(self.results / "manifest.json")
        manifest["model_sha256"] = "5"*64
        atomic_json(self.results / "manifest.json",manifest)
        with self.assertRaisesRegex(ValueError,"model_sha256"):
            bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)
        self.evaluation(p)
        result = bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)
        self.assertEqual(result["status"],"COMPLETED")
        self.assertTrue(bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)["already_recorded"])

    def test_real_ax_transition_after_five_completed_observations(self):
        self.init()
        for _ in range(4):
            p = bo.next_candidate(self.client,self.workspace,self.metadata)
            self.assertEqual(p["generation_node"],"Sobol")
            self.evaluation(p)
            bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)
        restored = bo.Client.load_from_json_file(filepath=str(self.workspace / "client.json"))
        p = bo.next_candidate(restored,self.workspace,self.metadata)
        self.assertEqual(p["trial_index"],5)
        self.assertNotEqual(p["generation_node"],"Sobol")
        self.assertGreaterEqual(p["parameters"]["substrate_temperature_K"],923.15)
        self.assertLessEqual(p["parameters"]["incident_energy_eV"],3)
        self.evaluation(p,undefined=True)
        result = bo.complete_candidate(restored,self.workspace,self.metadata,5,self.results)
        self.assertEqual(result["status"],"FAILED_UNDEFINED_SCORE")
        self.assertIsNone(result["scores"]["quality_score"])

    def test_bad_results_do_not_modify_client(self):
        self.init()
        p = bo.next_candidate(self.client,self.workspace,self.metadata)
        checksum = fingerprint(self.workspace / "client.json")
        (self.results / "scores.json").unlink()
        with self.assertRaisesRegex(FileNotFoundError,"Missing evaluation results"):
            bo.complete_candidate(self.client,self.workspace,self.metadata,p["trial_index"],self.results)
        self.assertEqual(fingerprint(self.workspace / "client.json"),checksum)
        with self.assertRaisesRegex(ValueError,"Unknown trial"):
            bo.find_trial(self.client,999)

    def test_hash_missing_provenance_and_boolean_metric_rejected(self):
        scores = read_json(self.results / "scores.json")
        scores["quality_score"] = True
        atomic_json(self.results / "scores.json",scores)
        with self.assertRaisesRegex(ValueError,"objective"):
            read_results(self.results)
        scores["quality_score"] = 1.4
        scores.pop("pelt_jump")
        atomic_json(self.results / "scores.json",scores)
        with self.assertRaisesRegex(ValueError,"provenance"):
            read_results(self.results)
        scores["pelt_jump"] = 1
        atomic_json(self.results / "scores.json",scores)
        with (self.results / "intensities.csv").open("a") as f:
            f.write("0,0,1.5,0,0,.2\n")
        with self.assertRaisesRegex(ValueError,"hash mismatch"):
            read_results(self.results)
        scores["intensities_sha256"] = fingerprint(self.results / "intensities.csv")
        atomic_json(self.results / "scores.json",scores)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            read_results(self.results)

    def test_bounds_and_existing_workspace(self):
        space = read_json(self.space)
        space["temperature_bounds_K"] = [1000,1100]
        path = self.root / "space.json"
        atomic_json(path,space)
        with self.assertRaisesRegex(ValueError,"outside"):
            bo.initialize(self.workspace,self.results,path)
        self.assertFalse(self.workspace.exists())
        self.init()
        with self.assertRaises(FileExistsError):
            bo.initialize(self.workspace,self.results,self.space)

    def test_unsafe_tar_paths_and_links_rejected(self):
        for name,kind in (("../escape",tarfile.REGTYPE),("C:/escape",tarfile.REGTYPE),
                          ("link",tarfile.SYMTYPE)):
            with self.subTest(name=name):
                file = self.root / "unsafe.tar"
                with tarfile.open(file,"w") as archive:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    archive.addfile(member)
                with tarfile.open(file) as archive,self.assertRaisesRegex(ValueError,"Unsafe"):
                    list(checked_members(archive))
