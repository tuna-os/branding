import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "branding-manifest.json"
TOOL_PATH = ROOT / "scripts" / "branding_manifest.py"


class ConsumerContractEndToEndTests(unittest.TestCase):
    """Exercise the shipped verification CLI the way a consumer runs it."""

    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.consumer = Path(tmp.name) / "consumer files"
        self.consumer.mkdir()
        self.tool = self.consumer / TOOL_PATH.name
        shutil.copy2(TOOL_PATH, self.tool)
        shutil.copy2(MANIFEST_PATH, self.consumer / MANIFEST_PATH.name)

    def run_cli(self, tool, *args, cwd):
        return subprocess.run(
            [sys.executable, str(tool), *map(str, args)],
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
        )

    def run_tool(self, *args):
        return self.run_cli(self.tool, *args, cwd=self.consumer)

    def install(self, asset, directory, text=None):
        target = self.consumer / directory / asset
        target.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            shutil.copy2(ROOT / asset, target)
        else:
            target.write_text(text, encoding="utf-8")
        return target

    def test_consumer_can_verify_every_pinned_asset(self):
        pairs = []
        for asset in self.manifest["assets"]:
            target = self.install(asset, "images")
            pairs.append(f"{asset}={target}")

        result = self.run_tool(
            "verify", "--manifest", self.consumer / MANIFEST_PATH.name, *pairs
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(pairs))
        for asset, line in zip(self.manifest["assets"], lines):
            with self.subTest(asset=asset):
                self.assertTrue(line.startswith(f"ok: {asset} = "), line)
                self.assertTrue(line.endswith(" (exact)"), line)

    def test_consumer_attribution_copy_verifies_as_canonical(self):
        asset = "wordmarks/tunaos.svg"
        text = (ROOT / asset).read_text(encoding="utf-8")
        self.assertIn("<svg", text)
        copy = self.install(
            asset,
            "installed",
            text.replace(
                "<svg", "<!-- Copied from tuna-os/branding with attribution. -->\n<svg", 1
            ),
        )

        result = self.run_tool(
            "verify", "--manifest", self.consumer / MANIFEST_PATH.name, f"{asset}={copy}"
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"ok: {asset} = {copy} (canonical)", result.stdout)

    def test_changed_artwork_fails_verification(self):
        asset = "marks/tunaos.svg"
        text = (ROOT / asset).read_text(encoding="utf-8")
        old = 'viewBox="0 0 128 128"'
        self.assertIn(old, text)
        copy = self.install(
            asset, "installed", text.replace(old, 'viewBox="0 0 128 127"', 1)
        )

        result = self.run_tool(
            "verify", "--manifest", self.consumer / MANIFEST_PATH.name, f"{asset}={copy}"
        )

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(
            f"FAIL: {asset} = {copy} (content differs from the manifest)", result.stdout
        )

    def test_update_round_trip_in_a_fresh_checkout(self):
        checkout = self.consumer.parent / "checkout"
        scripts = checkout / "scripts"
        scripts.mkdir(parents=True)
        tool = scripts / TOOL_PATH.name
        shutil.copy2(TOOL_PATH, tool)
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
            '<rect width="1" height="1"/></svg>\n'
        )
        for directory in ("marks", "wordmarks"):
            (checkout / directory).mkdir()
            (checkout / directory / "a.svg").write_text(svg, encoding="utf-8")
        (checkout / MANIFEST_PATH.name).write_text(
            '{"schema_version": 1, "assets": {}, "canonical_assets": {}}\n',
            encoding="utf-8",
        )

        updated = self.run_cli(tool, "update", cwd=checkout)

        self.assertEqual(updated.returncode, 0, updated.stdout + updated.stderr)
        manifest = json.loads((checkout / MANIFEST_PATH.name).read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(
            set(manifest["assets"]), {"marks/a.svg", "wordmarks/a.svg"}
        )
        self.assertEqual(
            set(manifest["canonical_assets"]), set(manifest["assets"])
        )
        for asset, digest in manifest["assets"].items():
            with self.subTest(asset=asset):
                expected = hashlib.sha256((checkout / asset).read_bytes()).hexdigest()
                self.assertEqual(digest, f"sha256:{expected}")

        pairs = [
            f"{asset}={checkout / asset}" for asset in sorted(manifest["assets"])
        ]
        verified = self.run_cli(
            tool, "verify", "--manifest", checkout / MANIFEST_PATH.name, *pairs, cwd=checkout
        )
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertNotIn("FAIL", verified.stdout)


if __name__ == "__main__":
    unittest.main()
