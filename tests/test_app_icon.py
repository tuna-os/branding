import hashlib
import importlib.util
import json
import struct
import unittest
from pathlib import Path
from xml.etree import ElementTree

from test_branding import svg_allowlist_problems

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "app-icon"
SIZES = (16, 22, 24, 32, 48, 64, 96, 128, 192, 256, 512)

_spec = importlib.util.spec_from_file_location(
    "branding_manifest", ROOT / "scripts" / "branding_manifest.py"
)
manifest_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(manifest_tool)


class AppIconTests(unittest.TestCase):
    def test_every_file_matches_its_digest(self):
        listed = {}
        for line in (ICON / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ", 1)
            listed[name] = digest
        found = {
            str(p.relative_to(ICON))
            for p in ICON.rglob("*")
            if p.is_file() and p.name != "SHA256SUMS"
        }
        self.assertEqual(set(listed), found)
        for name, digest in listed.items():
            self.assertEqual(hashlib.sha256((ICON / name).read_bytes()).hexdigest(), digest, name)

    def test_svgs_have_a_viewbox_and_no_external_reference(self):
        for name, box in (("fish.svg", "0 0 128 128"), ("fish-symbolic.svg", "0 0 16 16")):
            root = ElementTree.parse(ICON / name).getroot()
            self.assertEqual(root.get("viewBox"), box, name)
            text = (ICON / name).read_text()
            for bad in ("http://", "https://", "<image", "<script", "<text"):
                if bad == "http://":
                    text = text.replace("http://www.w3.org/", "")
                self.assertNotIn(bad, text, name)

    def test_svgs_use_only_allowlisted_svg(self):
        # The rules for marks/ and wordmarks/. The list of strings above does
        # not find a <style> element, a DOCTYPE, an event handler, an element
        # name with a prefix, or a URL that has no "http".
        svgs = sorted(ICON.rglob("*.svg"))
        self.assertTrue(svgs)
        for path in svgs:
            with self.subTest(svg=path.relative_to(ICON).as_posix()):
                self.assertEqual(svg_allowlist_problems(path.read_bytes()), [])

    def test_png_sizes(self):
        for size in SIZES:
            data = (ICON / f"png/fish-{size}.png").read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", data[16:24]), (size, size))

    def test_ico_and_icns_headers(self):
        ico = (ICON / "fish.ico").read_bytes()
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")
        self.assertGreaterEqual(struct.unpack("<H", ico[4:6])[0], 6)
        self.assertEqual((ICON / "fish.icns").read_bytes()[:4], b"icns")

    def test_colour_icon_is_the_master_mark(self):
        # fish.svg comes from noto-emoji, marks/tunaos.svg from the tunaOS
        # generator. Consumers verify an installed fish.svg copy with
        # `branding_manifest.py verify marks/tunaos.svg=COPY` (README.md,
        # "Application icon"), so the two must stay one artwork (#140).
        manifest = json.loads((ROOT / "branding-manifest.json").read_text())
        self.assertEqual(
            manifest_tool.canonical_digest(ICON / "fish.svg"),
            manifest["canonical_assets"]["marks/tunaos.svg"],
        )

    def test_licences_ship_with_the_assets(self):
        third = ICON / "third-party"
        self.assertIn(
            "Apache License", (third / "LICENSE-noto-emoji-images-Apache-2.0").read_text()
        )
        self.assertIn("SIL Open Font License", (third / "OFL-noto-emoji-font-1.1").read_text())


if __name__ == "__main__":
    unittest.main()
