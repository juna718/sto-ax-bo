"""Exercise Slurm submission with a fake sbatch; never schedule a real job."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import sto_ax_bo


@unittest.skipUnless(os.name == "posix", "POSIX shell wrapper test runs in Linux CI")
class SubmissionTests(unittest.TestCase):
    def test_dependency_and_repeated_submission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            work = root / "trial"
            work.mkdir()
            templates = Path(sto_ax_bo.__file__).with_name("templates")
            for name in ("submit.sh", "md.slurm", "cpu.slurm"):
                shutil.copyfile(templates / name, work / name)
            binaries = root / "bin"
            binaries.mkdir()
            sbatch = binaries / "sbatch"
            sbatch.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$CALL_LOG"\n'
                              'n=$(wc -l < "$CALL_LOG")\necho "$((1000+n))"\n')
            sbatch.chmod(0o755)
            solver = root / "solver"
            solver.mkdir()
            for name in ("bulk.exe", "surf.exe"):
                file = solver / name
                file.write_text("#!/bin/sh\nexit 0\n")
                file.chmod(0o755)
            (solver / "build.json").write_text('{}')
            log = root / "calls.log"
            env = {**os.environ, "PATH": str(binaries) + os.pathsep + os.environ["PATH"], "CALL_LOG": str(log)}
            command = ["bash", str(work / "submit.sh"), "test_account", "/bin/true", "/bin/true", "/bin/true", str(solver)]
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            subprocess.run(command, env=env, check=True, capture_output=True, text=True)
            calls = log.read_text().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn("--account=test_account", calls[0])
            self.assertIn("--dependency=afterok:1001", calls[1])
            self.assertIn("--kill-on-invalid-dep=yes", calls[1])
            self.assertEqual((work / "md.job").read_text().strip(), "1001")
            self.assertEqual((work / "cpu.job").read_text().strip(), "1002")
            command[2] = "changed_account"
            bad = subprocess.run(command, env=env, capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("Runtime paths/account changed", bad.stderr)
            self.assertEqual(log.read_text().splitlines(), calls)
