import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THRESHOLDS_PATH = ROOT / ".coverage-thresholds.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "coverage-gate.yml"
LOCKFILE_PATH = ROOT / ".github" / "workflows" / "actions.lock"
REQUIREMENTS_PATH = ROOT / "requirements-ci.txt"


class CoverageGateTests(unittest.TestCase):
    """The coverage threshold file and CI workflow stay wired and consistent."""

    def test_thresholds_schema(self):
        data = json.loads(THRESHOLDS_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)

        source = data.get("source")
        self.assertIsInstance(source, str)
        self.assertTrue(source)
        self.assertTrue((ROOT / source).is_dir(), f"missing coverage source directory: {source}")

        minimum = data.get("minimumStatementPercent")
        self.assertIsInstance(minimum, (int, float))
        self.assertNotIsInstance(minimum, bool)
        self.assertGreater(minimum, 0)
        self.assertLessEqual(minimum, 100)

    def test_workflow_reads_thresholds_and_runs_coverage(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn(".coverage-thresholds.json", workflow)
        self.assertIn("requirements-ci.txt", workflow)
        self.assertIn("coverage run", workflow)
        self.assertIn("coverage report", workflow)
        self.assertIn("--fail-under", workflow)

    def test_requirements_ci_pins_coverage(self):
        lines = [
            line.strip()
            for line in REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertTrue(
            any(re.fullmatch(r"coverage==\d+(?:\.\d+)+", line) for line in lines),
            f"coverage==<version> pin missing from {REQUIREMENTS_PATH}",
        )

    def test_requirements_ci_pins_fonttools(self):
        lines = REQUIREMENTS_PATH.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(re.fullmatch(r"fonttools==\d+(?:\.\d+)+", line.strip()) for line in lines),
            f"fonttools==<version> pin missing from {REQUIREMENTS_PATH}",
        )

    def test_ci_installs_requirements_before_contract_tests(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        install = workflow.find("pip install --quiet -r requirements-ci.txt")
        tests = workflow.find("unittest discover")
        self.assertNotEqual(install, -1)
        self.assertLess(install, tests)

    def test_actions_lock_tracks_coverage_gate_workflow(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)", workflow, flags=re.MULTILINE)
        self.assertTrue(uses)

        lockfile = LOCKFILE_PATH.read_text(encoding="utf-8")
        section = re.search(
            r"^\s*'\.github/workflows/coverage-gate\.yml':\n((?:\s+-\s+'[^']+'\n)+)",
            lockfile,
            flags=re.MULTILINE,
        )
        self.assertIsNotNone(section, "coverage-gate.yml missing from actions.lock")
        locked = re.findall(r"-\s+'([^']+)'", section.group(1))
        self.assertEqual(locked, uses)


if __name__ == "__main__":
    unittest.main()
