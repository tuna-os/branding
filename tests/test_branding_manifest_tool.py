import contextlib
import importlib.util
import io
import json
import os
import re
import runpy
import tempfile
import time
import tracemalloc
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock
from xml.etree.ElementTree import ParseError
from xml.parsers import expat

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "branding-manifest.json"

_spec = importlib.util.spec_from_file_location(
    "branding_manifest", ROOT / "scripts" / "branding_manifest.py"
)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)
fuzz_harness = runpy.run_path(str(ROOT / "tests" / "fuzz" / "fuzz_branding_manifest.py"))


class FuzzHarnessTests(unittest.TestCase):
    def test_unexpected_probe_exception_fails_the_run(self):
        def fail():
            raise RuntimeError("unexpected probe failure")

        with self.assertRaisesRegex(RuntimeError, "unexpected probe failure"):
            fuzz_harness["_probe"](
                "has_doctype",
                fail,
                Counter(),
            )

    def test_lookup_error_from_verify_copy_fails_the_run(self):
        tool = fuzz_harness["tool"]
        with mock.patch.object(tool, "verify_copy", side_effect=LookupError("escaped")):
            with self.assertRaisesRegex(LookupError, "escaped"):
                fuzz_harness["run"](iterations=1, seed=1)

    def test_lookup_error_from_has_doctype_is_handled(self):
        tool = fuzz_harness["tool"]
        with mock.patch.object(tool, "has_doctype", side_effect=LookupError("bogus")):
            with mock.patch.object(tool, "verify_copy", return_value=(False, "no")):
                counts = fuzz_harness["run"](iterations=1, seed=1)
        self.assertEqual(counts["has_doctype: handled XML/value error"], 1)


class CanonicalDigestTests(unittest.TestCase):
    """The canonical digest ignores packaging noise and nothing else."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def body(self, asset):
        """Return the asset with its XML declaration and comments removed."""
        text = (ROOT / asset).read_text(encoding="utf-8")
        text = re.sub(r"^<\?xml[^>]*\?>\s*", "", text)
        return re.sub(r"<!--.*?-->\s*", "", text, flags=re.S)

    def test_attribution_header_and_declaration_do_not_change_digest(self):
        # The shape fisherman vendors: the raw Noto file, a different XML
        # declaration and no attribution comment.
        asset = "marks/tunaos.svg"
        copy = self.write(
            "copy.svg",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!-- Used unmodified as this application's icon. -->\n" + self.body(asset),
        )
        self.assertNotEqual(tool.file_digest(copy), tool.file_digest(ROOT / asset))
        self.assertEqual(tool.canonical_digest(copy), tool.canonical_digest(ROOT / asset))

    def test_whitespace_stripping_does_not_change_digest(self):
        # GResource preprocess="xml-stripblanks" drops whitespace-only text.
        asset = "wordmarks/tunaos.svg"
        copy = self.write("copy.svg", re.sub(r">\s+<", "><", self.body(asset)))
        self.assertEqual(tool.canonical_digest(copy), tool.canonical_digest(ROOT / asset))

    def test_changed_artwork_changes_digest(self):
        asset = "marks/tunaos.svg"
        body = self.body(asset)
        changes = (
            ("#1483BC", "#1483BD"),
            ('viewBox="0 0 128 128"', 'viewBox="0 0 128 127"'),
        )
        for old, new in changes:
            with self.subTest(change=new):
                self.assertIn(old, body)
                copy = self.write("copy.svg", body.replace(old, new, 1))
                self.assertNotEqual(
                    tool.canonical_digest(copy), tool.canonical_digest(ROOT / asset)
                )


class VerifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_exact_copy_verifies_as_exact(self):
        self.assertEqual(
            tool.verify_copy(self.manifest, "marks/bonito.svg", ROOT / "marks/bonito.svg"),
            (True, "exact"),
        )

    def test_commented_copy_verifies_as_canonical(self):
        copy = self.dir / "tunaos.svg"
        text = (ROOT / "marks/tunaos.svg").read_text(encoding="utf-8")
        copy.write_text(re.sub(r"<!--.*?-->\s*", "", text, flags=re.S), encoding="utf-8")
        self.assertEqual(
            tool.verify_copy(self.manifest, "marks/tunaos.svg", copy), (True, "canonical")
        )

    def test_rejects_copy_with_doctype(self):
        text = (ROOT / "marks/tunaos.svg").read_text(encoding="utf-8")
        doctypes = (
            '<!DOCTYPE svg SYSTEM "https://example.invalid/a.dtd">',
            '<!DOCTYPE svg [<!ENTITY x "y">]>',
            '<!DOCTYPE svg [<!ENTITY % r SYSTEM "https://example.invalid/a.dtd"> %r;'
            ' <!ATTLIST svg onload CDATA "alert(1)">]>',
        )
        for index, doctype in enumerate(doctypes):
            with self.subTest(doctype=doctype):
                copy = self.dir / f"doctype{index}.svg"
                copy.write_text(text.replace("<svg", doctype + "<svg", 1), encoding="utf-8")
                ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
                self.assertFalse(ok)
                self.assertIn("DOCTYPE", detail)

    def test_rejects_deeply_nested_copy_quickly(self):
        copy = self.dir / "deep.svg"
        copy.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg">'
            + "<g>" * 100_000 + "</g>" * 100_000 + "</svg>",
            encoding="utf-8",
        )
        # Fail fast on a regression: canonicalizing this file takes minutes.
        with mock.patch.object(tool, "canonicalize", side_effect=AssertionError("reached")):
            ok, detail = tool.verify_copy(self.manifest, "marks/albacore.svg", copy)
        self.assertFalse(ok)
        self.assertIn("too large or too deeply nested", detail)

        started = time.monotonic()
        tool.verify_copy(self.manifest, "marks/albacore.svg", copy)
        self.assertLess(time.monotonic() - started, 2)

    def test_rejects_copy_with_too_many_namespace_declarations(self):
        # canonicalize() also takes quadratic time in the number of these.
        copy = self.dir / "namespaces.svg"
        copy.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"'
            + "".join(f' xmlns:p{i}="u{i}" p{i}:a=""' for i in range(25_000))
            + "/>",
            encoding="utf-8",
        )
        with mock.patch.object(tool, "canonicalize", side_effect=AssertionError("reached")):
            ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn("too many namespace declarations", detail)

    def assert_rejected_before_canonicalize(self, content, message):
        copy = self.dir / "hostile.svg"
        copy.write_text(content, encoding="utf-8")
        self.assertLess(copy.stat().st_size, 1024 * 1024)
        with mock.patch.object(tool, "canonicalize", side_effect=AssertionError("reached")):
            ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn(message, detail)

    def test_rejects_copy_with_a_long_namespace_uri_or_prefix(self):
        # canonicalize() expands every name to {uri}name, and writes the prefix
        # of every name, so either one multiplies by the number of names.
        svg = 'xmlns="http://www.w3.org/2000/svg"'
        uri = "u" * 500_000
        prefix = "p" * 20_000
        cases = {
            "default URI": f'<svg xmlns="{uri}">' + "<g/>" * 100_000 + "</svg>",
            "prefixed URI, elements": (
                f'<svg xmlns:p="{uri}">' + "<p:g/>" * 50_000 + "</svg>"
            ),
            "prefixed URI, attributes": (
                f'<svg {svg} xmlns:p="{uri}">' + '<g p:a=""/>' * 30_000 + "</svg>"
            ),
            # A short alias keeps the input small; the output uses the long one.
            "prefix": (
                f'<svg {svg} xmlns:{prefix}="u" xmlns:s="u">' + "<s:g/>" * 20_000 + "</svg>"
            ),
        }
        for case, content in cases.items():
            with self.subTest(case=case):
                self.assert_rejected_before_canonicalize(content, "declaration that is too long")

    def test_stops_at_a_doctype_without_parsing_the_rest(self):
        # A DTD can add attributes and entity text to every element. The error
        # at the end of this file shows that expat does not get that far.
        self.assert_rejected_before_canonicalize(
            '<!DOCTYPE svg [<!ATTLIST g a CDATA "x">]><svg><g/></mismatched>', "DOCTYPE"
        )

    def test_hashes_a_huge_copy_without_loading_it_into_memory(self):
        copy = self.dir / "huge.svg"
        with copy.open("wb") as stream:
            stream.truncate(64 * 1024 * 1024)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn("too large", detail)
        self.assertLess(tracemalloc.get_traced_memory()[1], 8 * 1024 * 1024)

    def test_rejects_oversized_copy(self):
        copy = self.dir / "big.svg"
        copy.write_text("<svg>" + " " * (1024 * 1024) + "</svg>", encoding="utf-8")
        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn("too large or too deeply nested", detail)

    def test_rejects_other_asset_unknown_name_missing_and_unparseable_file(self):
        garbage = self.dir / "garbage.svg"
        garbage.write_text("not xml", encoding="utf-8")
        unknown_encoding = self.dir / "unknown-encoding.svg"
        unknown_encoding.write_bytes(
            b'<?xml version="1.0" encoding="unknown-enc"?><svg/>'
        )
        cases = {
            "other asset": ("marks/marlin.svg", ROOT / "marks/tunaos.svg"),
            "unknown asset": ("marks/nope.svg", ROOT / "marks/tunaos.svg"),
            "missing file": ("marks/tunaos.svg", self.dir / "missing.svg"),
            "unparseable": ("marks/tunaos.svg", garbage),
            "unknown encoding": ("marks/tunaos.svg", unknown_encoding),
        }
        for case, (asset, copy) in cases.items():
            with self.subTest(case=case):
                ok, detail = tool.verify_copy(self.manifest, asset, copy)
                self.assertFalse(ok)
                if case == "unknown encoding":
                    self.assertIn("not parseable XML", detail)

    def test_cli_exit_status(self):
        good = f"marks/tunaos.svg={ROOT / 'marks/tunaos.svg'}"
        bad = f"marks/marlin.svg={ROOT / 'marks/tunaos.svg'}"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tool.main(["verify", "--manifest", str(MANIFEST_PATH), good]), 0)
            self.assertEqual(tool.main(["verify", "--manifest", str(MANIFEST_PATH), good, bad]), 1)


    def test_directory_copy_is_reported_as_a_directory(self):
        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", self.dir)
        self.assertFalse(ok)
        self.assertIn("directory", detail)
        self.assertNotIn("does not exist", detail)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any file")
    def test_unreadable_copy_fails_instead_of_raising(self):
        copy = self.dir / "locked.svg"
        copy.write_bytes((ROOT / "marks/tunaos.svg").read_bytes())
        copy.chmod(0)
        self.addCleanup(copy.chmod, 0o644)
        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn("cannot be read", detail)

    def test_oserror_while_reading_the_copy_fails_instead_of_raising(self):
        for name in ("file_digest", "canonical_digest", "has_doctype"):
            with self.subTest(step=name):
                copy = self.dir / "copy.svg"
                # Not byte-identical, so the canonical steps run.
                copy.write_text("<svg/>", encoding="utf-8")
                with mock.patch.object(tool, name, side_effect=PermissionError("denied")):
                    ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
                self.assertFalse(ok)
                self.assertIn("cannot be read", detail)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any file")
    def test_cli_reports_every_pair_after_an_unreadable_copy(self):
        locked = self.dir / "locked.svg"
        locked.write_bytes((ROOT / "marks/tunaos.svg").read_bytes())
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o644)
        good = ROOT / "marks/tunaos.svg"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = tool.main(
                [
                    "verify", "--manifest", str(MANIFEST_PATH),
                    f"marks/tunaos.svg={locked}", f"marks/tunaos.svg={self.dir}",
                    f"marks/tunaos.svg={good}",
                ]
            )
        self.assertEqual(status, 1)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("FAIL: "))
        self.assertTrue(lines[1].startswith("FAIL: "))
        self.assertTrue(lines[2].startswith("ok: "))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any file")
    def test_copy_in_an_unsearchable_directory_is_not_reported_as_missing(self):
        locked = self.dir / "locked"
        locked.mkdir()
        copy = locked / "tunaos.svg"
        copy.write_bytes((ROOT / "marks/tunaos.svg").read_bytes())
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)

        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", copy)
        self.assertFalse(ok)
        self.assertIn("cannot be read", detail)
        self.assertNotIn("does not exist", detail)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = tool.main(
                [
                    "verify", "--manifest", str(MANIFEST_PATH),
                    f"marks/tunaos.svg={copy}",
                    f"marks/tunaos.svg={ROOT / 'marks/tunaos.svg'}",
                ]
            )
        self.assertEqual(status, 1)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("FAIL: "))
        self.assertTrue(lines[1].startswith("ok: "))

    def test_path_below_a_file_is_reported_as_missing(self):
        parent = self.dir / "file"
        parent.write_bytes(b"")
        ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", parent / "copy.svg")
        self.assertFalse(ok)
        self.assertIn("does not exist", detail)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_fifo_copy_is_rejected_without_being_opened(self):
        fifo = self.dir / "fifo.svg"
        os.mkfifo(fifo)
        with mock.patch.object(tool, "file_digest", side_effect=AssertionError("opened")):
            ok, detail = tool.verify_copy(self.manifest, "marks/tunaos.svg", fifo)
        self.assertFalse(ok)
        self.assertIn("is not a regular file", detail)

    def verify_cli(self, manifest_arg):
        err = io.StringIO()
        out = io.StringIO()
        pair = f"marks/tunaos.svg={ROOT / 'marks/tunaos.svg'}"
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = tool.main(["verify", "--manifest", str(manifest_arg), pair])
        return status, out.getvalue(), err.getvalue()

    def test_cli_rejects_a_missing_manifest(self):
        status, out, err = self.verify_cli(self.dir / "nonexistent.json")
        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "))
        self.assertNotIn("Traceback", err)

    def test_cli_rejects_a_directory_as_manifest(self):
        status, _, err = self.verify_cli(self.dir)
        self.assertEqual(status, 2)
        self.assertTrue(err.startswith("error: "))

    def test_cli_rejects_an_invalid_manifest(self):
        valid = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        cases = {
            "not json": "garbage",
            "not utf-8": b"\xff\xfe{}",
            "not an object": "[]",
            "assets is a list": json.dumps({**valid, "assets": []}),
            "assets is null": json.dumps({**valid, "assets": None}),
            "canonical_assets is a string": json.dumps({**valid, "canonical_assets": "x"}),
        }
        for case, content in cases.items():
            with self.subTest(case=case):
                path = self.dir / "manifest.json"
                if isinstance(content, bytes):
                    path.write_bytes(content)
                else:
                    path.write_text(content, encoding="utf-8")
                status, out, err = self.verify_cli(path)
                self.assertEqual(status, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("error: "), err)
                self.assertNotIn("Traceback", err)

    def test_cli_rejects_a_deeply_nested_manifest(self):
        path = self.dir / "manifest.json"
        path.write_text("[" * 200_000, encoding="utf-8")
        status, out, err = self.verify_cli(path)
        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertNotIn("Traceback", err)

    def test_cli_rejects_a_pair_without_asset_or_file(self):
        for pair in ("marks/tunaos.svg", "=file.svg", "marks/tunaos.svg="):
            with self.subTest(pair=pair):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as raised:
                        tool.main(["verify", "--manifest", str(MANIFEST_PATH), pair])
                self.assertEqual(raised.exception.code, 2)


class UpdateCommandTests(unittest.TestCase):
    """`update` rewrites the manifest of the checkout named by --root."""

    SVG = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        '<rect width="1" height="1"/></svg>'
    )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory in tool.ASSET_DIRS:
            (self.root / directory).mkdir()
            (self.root / directory / "a.svg").write_text(self.SVG, encoding="utf-8")
        (self.root / tool.MANIFEST_NAME).write_text(
            '{"schema_version": 1, "assets": {}, "canonical_assets": {}}\n', encoding="utf-8"
        )

    def update(self):
        self.assertEqual(tool.main(["update", "--root", str(self.root)]), 0)
        return json.loads((self.root / tool.MANIFEST_NAME).read_text(encoding="utf-8"))

    def update_cli(self):
        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = tool.main(["update", "--root", str(self.root)])
        return status, out.getvalue(), err.getvalue()

    def test_update_writes_a_digest_for_every_asset(self):
        manifest = self.update()
        names = {"marks/a.svg", "wordmarks/a.svg"}
        self.assertEqual(set(manifest["assets"]), names)
        self.assertEqual(set(manifest["canonical_assets"]), names)
        self.assertEqual(manifest["schema_version"], 1)

    def test_update_follows_a_changed_asset(self):
        before = self.update()["assets"]["marks/a.svg"]
        (self.root / "marks" / "a.svg").write_text(
            self.SVG.replace('width="1"', 'width="2"'), encoding="utf-8"
        )
        self.assertNotEqual(self.update()["assets"]["marks/a.svg"], before)

    def assert_update_rejected(self, message):
        manifest_path = self.root / tool.MANIFEST_NAME
        before = manifest_path.read_bytes()

        status, out, err = self.update_cli()

        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn(message, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_rejects_missing_asset_directory_and_leaves_manifest_unchanged(self):
        self.update()
        for directory in tool.ASSET_DIRS:
            with self.subTest(directory=directory):
                moved = self.root / f"{directory}.moved"
                (self.root / directory).rename(moved)
                self.assert_update_rejected(f"{directory}: asset directory is missing")
                moved.rename(self.root / directory)

    def test_update_rejects_checkout_without_svgs_and_leaves_manifest_unchanged(self):
        self.update()
        for directory in tool.ASSET_DIRS:
            (self.root / directory / "a.svg").unlink()
        self.assert_update_rejected("no SVG assets found")

    def test_update_removes_the_entry_of_a_deleted_mark(self):
        self.update()
        (self.root / "marks" / "a.svg").unlink()
        manifest = self.update()
        self.assertEqual(set(manifest["assets"]), {"wordmarks/a.svg"})
        self.assertEqual(set(manifest["canonical_assets"]), {"wordmarks/a.svg"})

    def test_update_rejects_malformed_svg_and_leaves_manifest_unchanged(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        before = manifest_path.read_bytes()
        (self.root / "marks" / "bad.svg").write_text("<svg", encoding="utf-8")

        status, out, err = self.update_cli()

        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn("bad.svg", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_rejects_doctype_svg_and_leaves_manifest_unchanged(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        before = manifest_path.read_bytes()
        doctypes = (
            '<!DOCTYPE svg [<!ENTITY x "y">]><svg xmlns="http://www.w3.org/2000/svg"/>',
            '<!DOCTYPE svg SYSTEM "https://example.invalid/a.dtd">'
            '<svg xmlns="http://www.w3.org/2000/svg"/>',
        )
        for content in doctypes:
            with self.subTest(content=content):
                (self.root / "marks" / "bad.svg").write_text(content, encoding="utf-8")

                status, out, err = self.update_cli()

                self.assertEqual(status, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("error: "), err)
                self.assertIn("bad.svg", err)
                self.assertIn("DOCTYPE", err)
                self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_rejects_missing_manifest(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        manifest_path.unlink()

        status, out, err = self.update_cli()

        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn(tool.MANIFEST_NAME, err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(manifest_path.exists())

    def test_update_rejects_invalid_manifest_and_leaves_bytes_unchanged(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        for case, content in (
            ("not json", "garbage"),
            ("not utf-8", b"\xff\xfe{}"),
            ("not an object", "[]"),
        ):
            with self.subTest(case=case):
                if isinstance(content, bytes):
                    manifest_path.write_bytes(content)
                else:
                    manifest_path.write_text(content, encoding="utf-8")
                before = manifest_path.read_bytes()

                status, out, err = self.update_cli()

                self.assertEqual(status, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("error: "), err)
                self.assertIn(tool.MANIFEST_NAME, err)
                self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_rejects_a_deeply_nested_manifest(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        manifest_path.write_text("[" * 200_000, encoding="utf-8")
        before = manifest_path.read_bytes()

        status, out, err = self.update_cli()

        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn(tool.MANIFEST_NAME, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_rejects_unknown_encoding_svg_and_leaves_manifest_unchanged(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        before = manifest_path.read_bytes()
        (self.root / "marks" / "bad.svg").write_bytes(
            b'<?xml version="1.0" encoding="unknown-enc"?><svg/>'
        )

        status, out, err = self.update_cli()

        self.assertEqual(status, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("error: "), err)
        self.assertIn("bad.svg", err)
        self.assertEqual(manifest_path.read_bytes(), before)

    def test_update_handles_expected_errors_without_writing_manifest(self):
        manifest_path = self.root / tool.MANIFEST_NAME
        before = manifest_path.read_bytes()
        cases = (
            ("file_digest", PermissionError("denied")),
            ("has_doctype", expat.ExpatError("malformed")),
            ("has_doctype", LookupError("unknown encoding")),
            ("canonical_digest", ParseError("bad xml")),
            ("build_manifest", ValueError("invalid")),
        )
        for target, error in cases:
            with self.subTest(target=target, error=type(error).__name__):
                with mock.patch.object(tool, target, side_effect=error):
                    status, out, err = self.update_cli()

                self.assertEqual(status, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("error: "), err)
                self.assertEqual(manifest_path.read_bytes(), before)


class ManifestIsCurrentTests(unittest.TestCase):
    def test_canonical_assets_name_every_asset(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["canonical_assets"]), set(tool.asset_names(ROOT)))
        self.assertEqual(set(manifest["canonical_assets"]), set(manifest["assets"]))

    def test_update_reproduces_committed_manifest(self):
        # The committed manifest is exactly what `branding_manifest.py update`
        # writes, so both digest maps are current and nothing is hand-edited.
        self.assertEqual(
            tool.render_manifest(tool.build_manifest(ROOT)),
            MANIFEST_PATH.read_text(encoding="utf-8"),
            "run: python3 scripts/branding_manifest.py update",
        )


if __name__ == "__main__":
    unittest.main()
