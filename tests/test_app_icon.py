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
# ICNS chunk type to the pixel size of its PNG.
ICNS_SIZES = {
    b"ic07": 128,
    b"ic08": 256,
    b"ic09": 512,
    b"ic10": 1024,
    b"ic11": 32,
    b"ic12": 64,
    b"ic13": 256,
    b"ic14": 512,
}

_spec = importlib.util.spec_from_file_location(
    "branding_manifest", ROOT / "scripts" / "branding_manifest.py"
)
manifest_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(manifest_tool)

_spec = importlib.util.spec_from_file_location(
    "make_app_icon", ROOT / "scripts" / "make_app_icon.py"
)
make_app_icon = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make_app_icon)


def png_size(data):
    """(width, height) from the IHDR of a PNG, or None if data is not one."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", data[16:24])


def ico_problems(data):
    if len(data) < 6 or data[:4] != b"\x00\x00\x01\x00":
        return ["not an ICO"]
    count = struct.unpack_from("<H", data, 4)[0]
    if len(data) < 6 + 16 * count:
        return ["directory is truncated"]
    problems, sizes = [], []
    for i in range(count):
        width, height, *_, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        size = (width or 256, height or 256)
        sizes.append(size)
        if not length or offset + length > len(data):
            problems.append(f"entry {i}: payload is empty or out of bounds")
        elif png_size(data[offset : offset + length]) != size:
            problems.append(f"entry {i}: payload is not a PNG of size {size}")
    if sorted(sizes) != [(s, s) for s in sorted(make_app_icon.ICO_SIZES)]:
        problems.append(f"wrong entry sizes: {sizes}")
    return problems


def icns_problems(data):
    if len(data) < 8 or data[:4] != b"icns":
        return ["not an ICNS"]
    if struct.unpack_from(">I", data, 4)[0] != len(data):
        return ["header length is not the file size"]
    problems, seen, offset = [], set(), 8
    while offset < len(data):
        if len(data) - offset < 8:
            return problems + ["trailing bytes after the last chunk"]
        kind, length = struct.unpack_from(">4sI", data, offset)
        if length < 8 or offset + length > len(data):
            return problems + [f"chunk {kind} has a bad length"]
        seen.add(kind)
        size = ICNS_SIZES.get(kind)
        if size and png_size(data[offset + 8 : offset + length]) != (size, size):
            problems.append(f"chunk {kind} is not a PNG of size {size}")
        offset += length
    if missing := ICNS_SIZES.keys() - seen:
        problems.append(f"missing chunks: {sorted(missing)}")
    return problems


def make_ico(entries):
    """ICO bytes for (size, payload) pairs."""
    head = struct.pack("<HHH", 0, 1, len(entries))
    offset = len(head) + 16 * len(entries)
    body = b""
    for size, payload in entries:
        side = size % 256
        head += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(payload), offset + len(body))
        body += payload
    return head + body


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

    def test_ico_and_icns_contents(self):
        self.assertEqual(ico_problems((ICON / "fish.ico").read_bytes()), [])
        self.assertEqual(icns_problems((ICON / "fish.icns").read_bytes()), [])

    def test_ico_rejects_duplicate_empty_entries(self):
        self.assertNotEqual(ico_problems(make_ico([(16, b"")] * 6)), [])

    def test_ico_rejects_a_missing_size(self):
        png = {s: (ICON / f"png/fish-{s}.png").read_bytes() for s in make_app_icon.ICO_SIZES}
        self.assertEqual(ico_problems(make_ico(list(png.items()))), [])
        for missing in png:
            with self.subTest(missing=missing):
                rest = [(s, data) for s, data in png.items() if s != missing]
                self.assertNotEqual(ico_problems(make_ico(rest)), [])

    def test_icns_rejects_a_bare_magic(self):
        self.assertNotEqual(icns_problems(b"icns"), [])

    def test_icns_rejects_a_truncated_file(self):
        data = (ICON / "fish.icns").read_bytes()
        cut = data[: len(data) // 2]
        self.assertNotEqual(icns_problems(cut), [])
        # A corrected header length must not hide the cut chunk.
        self.assertNotEqual(icns_problems(cut[:4] + struct.pack(">I", len(cut)) + cut[8:]), [])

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
