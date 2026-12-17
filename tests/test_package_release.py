import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "package_release", ROOT / "scripts" / "package_release.py"
)
packager = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(packager)


class ValidateTagTests(unittest.TestCase):
    def test_accepts_semver_tags(self):
        for tag in ("v0.1.0", "v1.2.3", "v10.20.30", "v0.1.0-rc.1", "v2.0.0-alpha-1"):
            with self.subTest(tag=tag):
                self.assertEqual(packager.validate_tag(tag), tag)

    def test_rejects_non_semver_tags(self):
        for tag in ("", "0.1.0", "v1.0", "v01.0.0", "v1.0.0+build1", "main", "../v0.1.0"):
            with self.subTest(tag=tag):
                with self.assertRaises(ValueError):
                    packager.validate_tag(tag)

    def test_cli_validate_tag(self):
        self.assertEqual(packager.main(["--validate-tag", "v0.1.0"]), 0)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(packager.main(["--validate-tag", "0.1.0"]), 2)


class PackageReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_collect_release_files_includes_contract_and_excludes_dev_files(self):
        rel_paths = {p.as_posix() for p in packager.collect_release_files(ROOT)}
        self.assertIn("branding-manifest.json", rel_paths)
        self.assertIn("LICENSE", rel_paths)
        self.assertIn("NOTICE", rel_paths)
        self.assertIn("README.md", rel_paths)
        self.assertIn("scripts/branding_manifest.py", rel_paths)
        self.assertIn("app-icon/SHA256SUMS", rel_paths)
        self.assertIn("app-icon/fish.svg", rel_paths)
        self.assertIn("marks/tunaos.svg", rel_paths)
        self.assertIn("wordmarks/tunaos.svg", rel_paths)
        for excluded in ("AGENTS.md", "CONTRIBUTING.md", "ROADMAP.md", "ruff.toml"):
            self.assertNotIn(excluded, rel_paths)
        self.assertFalse(any(p.startswith((".github/", "tests/")) for p in rel_paths))
        self.assertFalse(any("__pycache__" in p or p.endswith(".pyc") for p in rel_paths))

    def test_build_release_archive_is_deterministic_and_verifiable(self):
        out_a = self.dir / "a"
        out_b = self.dir / "b"
        archive_a, sum_a = packager.build_release_archive(
            "v0.1.0", root=ROOT, output_dir=out_a, mtime=1700000000
        )
        archive_b, sum_b = packager.build_release_archive(
            "v0.1.0", root=ROOT, output_dir=out_b, mtime=1700000000
        )

        self.assertEqual(archive_a.name, "tunaos-branding-v0.1.0.tar.gz")
        self.assertEqual(sum_a.name, "tunaos-branding-v0.1.0.tar.gz.sha256")
        self.assertEqual(archive_a.read_bytes(), archive_b.read_bytes())
        self.assertEqual(sum_a.read_text(encoding="utf-8"), sum_b.read_text(encoding="utf-8"))

        digest, filename = sum_a.read_text(encoding="utf-8").strip().split("  ", 1)
        self.assertEqual(filename, archive_a.name)
        self.assertEqual(digest, hashlib.sha256(archive_a.read_bytes()).hexdigest())

        unpack_dir = self.dir / "unpacked"
        unpack_dir.mkdir()
        with tarfile.open(archive_a, "r:gz") as tar:
            members = tar.getmembers()
            self.assertTrue(all(m.name.startswith("tunaos-branding-v0.1.0") for m in members))
            self.assertTrue(all(m.uid == 0 and m.gid == 0 for m in members))
            self.assertTrue(all(m.uname == "root" and m.gname == "root" for m in members))
            if hasattr(tarfile, "data_filter"):
                tar.extractall(unpack_dir, filter="data")
            else:
                for member in members:
                    self.assertFalse(member.name.startswith("/") or ".." in Path(member.name).parts)
                tar.extractall(unpack_dir)

        extracted_root = unpack_dir / "tunaos-branding-v0.1.0"
        result = subprocess.run(
            [
                sys.executable,
                str(extracted_root / "scripts" / "branding_manifest.py"),
                "verify",
                "--manifest",
                str(extracted_root / "branding-manifest.json"),
                f"marks/tunaos.svg={extracted_root / 'marks' / 'tunaos.svg'}",
                f"wordmarks/tunaos.svg={extracted_root / 'wordmarks' / 'tunaos.svg'}",
                f"marks/tunaos.svg={extracted_root / 'app-icon' / 'fish.svg'}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_resolve_mtime_uses_source_date_epoch(self):
        with mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1735689600"}, clear=False):
            self.assertEqual(packager.resolve_mtime(), 1735689600)
        with mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": ""}, clear=False):
            self.assertEqual(packager.resolve_mtime(), 0)
        with self.assertRaises(ValueError):
            packager.resolve_mtime(-1)

    def test_rejects_missing_required_file_and_symlinks(self):
        tree = self.dir / "fixture"
        shutil.copytree(ROOT / "marks", tree / "marks")
        shutil.copytree(ROOT / "wordmarks", tree / "wordmarks")
        shutil.copytree(ROOT / "app-icon", tree / "app-icon")
        (tree / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts" / "branding_manifest.py", tree / "scripts")
        for doc in ("LICENSE", "NOTICE", "README.md", "branding-manifest.json"):
            shutil.copy2(ROOT / doc, tree / doc)

        (tree / "marks" / "link.svg").symlink_to("tunaos.svg")
        with self.assertRaises(ValueError):
            packager.collect_release_files(tree)
        (tree / "marks" / "link.svg").unlink()

        (tree / "NOTICE").unlink()
        with contextlib.redirect_stderr(io.StringIO()):
            rc = packager.main(
                ["--tag", "v0.1.0", "--root", str(tree), "--output-dir", str(self.dir)]
            )
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
