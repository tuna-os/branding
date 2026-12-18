import hashlib
import importlib.util
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from test_branding import svg_allowlist_problems

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "make_app_icon", ROOT / "scripts" / "make_app_icon.py"
)
make_app_icon = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_app_icon)

try:
    import fontTools  # noqa: F401

    HAVE_FONTTOOLS = True
except ImportError:
    HAVE_FONTTOOLS = False


def build_font(path):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    pen = TTGlyphPen(None)
    pen.moveTo((100, 0))
    pen.lineTo((100, 800))
    pen.lineTo((500, 400))
    pen.closePath()
    glyph = pen.glyph()
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "fish"])
    fb.setupCharacterMap({make_app_icon.FISH: "fish"})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "fish": glyph})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "fish": (600, 100)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "T", "styleName": "R"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(path)


class SymbolicTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_FONTTOOLS, "fontTools not installed")
    def test_symbolic_is_allowlisted_svg_with_viewbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            font = Path(tmp) / "t.ttf"
            build_font(font)
            svg = make_app_icon.symbolic(font)
        self.assertEqual(svg_allowlist_problems(svg), [])
        root = ElementTree.fromstring(svg.encode())
        self.assertEqual(root.get("viewBox"), "0 0 16 16")
        d = root[0].get("d")
        self.assertTrue(d and d.startswith("M"))


class WriteSumsTests(unittest.TestCase):
    def test_lists_every_file_with_correct_digest_and_no_extras(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "png").mkdir()
            (out / "third-party").mkdir()
            files = {
                "fish.svg": b"<svg/>",
                "png/fish-16.png": b"\x89PNG",
                "third-party/LICENSE": b"license",
            }
            for name, data in files.items():
                (out / name).write_bytes(data)
            (out / "SHA256SUMS").write_text("stale\n")
            make_app_icon.write_sums(out)
            listed = {}
            for line in (out / "SHA256SUMS").read_text().splitlines():
                digest, name = line.split("  ", 1)
                listed[name] = digest
        self.assertEqual(set(listed), set(files))
        for name, data in files.items():
            self.assertEqual(listed[name], hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    unittest.main()
