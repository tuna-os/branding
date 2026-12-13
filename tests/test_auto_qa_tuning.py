import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / ".github" / "auto-qa-tuning.json"
WORKFLOWS_DIR = ROOT / ".github" / "workflows"


def _workflow_job_ids(workflow_path: Path) -> set[str]:
    """Extract top-level job IDs from a GitHub Actions workflow YAML file."""
    job_ids: set[str] = set()
    in_jobs = False
    job_indent: int | None = None

    for raw_line in workflow_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            in_jobs = stripped == "jobs:" or stripped.startswith("jobs:")
            job_indent = None
            continue
        if not in_jobs:
            continue
        if job_indent is None:
            job_indent = indent
        if indent == job_indent:
            match = re.match(r"^([A-Za-z0-9_-]+)\s*:", stripped)
            if match:
                job_ids.add(match.group(1))
    return job_ids


class AutoQaTuningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    def test_config_file_exists(self):
        self.assertTrue(CONFIG_PATH.is_file(), ".github/auto-qa-tuning.json must exist")

    def test_config_matches_shared_tuner_schema(self):
        config = self.config
        self.assertIsInstance(config, dict)
        self.assertEqual(config.get("version"), 1)

        for key in ("window_days", "min_sample_runs", "step"):
            value = config.get(key)
            self.assertIsInstance(value, (int, float))
            self.assertNotIsInstance(value, bool)
            self.assertGreater(value, 0, f"{key} must be positive")

        gates = config.get("gates")
        self.assertIsInstance(gates, list)
        self.assertTrue(gates, "gates must be non-empty")

        seen_names: set[str] = set()
        for gate in gates:
            with self.subTest(gate=gate):
                self.assertIsInstance(gate, dict)
                for key in ("name", "workflow"):
                    value = gate.get(key)
                    self.assertIsInstance(value, str)
                    self.assertTrue(value, f"{key} must be non-empty")
                self.assertNotIn(gate["name"], seen_names, f"duplicate gate name: {gate['name']}")
                seen_names.add(gate["name"])

                for key in ("alert_threshold", "min_threshold", "max_threshold"):
                    threshold = gate.get(key)
                    self.assertIsInstance(threshold, (int, float))
                    self.assertNotIsInstance(threshold, bool)
                    self.assertGreaterEqual(threshold, 0)
                    self.assertLessEqual(threshold, 1)

                self.assertLessEqual(gate["min_threshold"], gate["alert_threshold"])
                self.assertLessEqual(gate["alert_threshold"], gate["max_threshold"])

    def test_gates_reference_existing_workflows_and_jobs(self):
        for gate in self.config["gates"]:
            with self.subTest(gate=gate["name"], workflow=gate["workflow"]):
                workflow_path = WORKFLOWS_DIR / gate["workflow"]
                self.assertTrue(
                    workflow_path.is_file(),
                    f"missing workflow {gate['workflow']} for gate {gate['name']}",
                )
                job_ids = _workflow_job_ids(workflow_path)
                self.assertIn(
                    gate["name"],
                    job_ids,
                    f"gate {gate['name']!r} not found in "
                    f"{gate['workflow']} jobs ({sorted(job_ids)})",
                )


if __name__ == "__main__":
    unittest.main()
