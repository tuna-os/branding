#!/usr/bin/env python3
"""Regenerate and verify the digests in branding-manifest.json.

The manifest binds each asset to two SHA-256 digests:

``assets``
    Digest of the exact file bytes. Only a byte-for-byte copy matches it.

``canonical_assets``
    Digest of the file in XML Canonical form (C14N 2.0) with comments removed
    and leading/trailing whitespace stripped from text (``xml:space="preserve"``
    is honoured). A copy keeps this digest when it only adds or drops comments
    (for example an attribution header), changes the XML declaration, or is
    passed through a whitespace-stripping step such as GResource
    ``preprocess="xml-stripblanks"``. A changed element, attribute, colour,
    path or viewBox changes it.

Standard library only, so consumers can vendor this file next to the manifest.

Usage, from the root of this repository:

    python3 scripts/branding_manifest.py update

Usage, from a consumer that vendors copies of the marks:

    python3 branding_manifest.py verify --manifest branding-manifest.json \\
        marks/tunaos.svg=data/images/tunaos.svg ...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import stat
import sys
from pathlib import Path
from xml.etree.ElementTree import ParseError, canonicalize
from xml.parsers import expat

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_NAME = "branding-manifest.json"
ASSET_DIRS = ("marks", "wordmarks")
# Limits on a copy that is not byte-identical, far above any real asset.
# canonicalize() takes time quadratic in the element depth and in the number of
# namespace declarations. It also expands every element and attribute name with
# its namespace URI and writes its prefix, so a long URI or prefix costs time and
# memory once per name.
MAX_COPY_BYTES = 1024 * 1024
MAX_COPY_DEPTH = 100
MAX_COPY_NAMESPACES = 100
MAX_COPY_NAMESPACE_CHARS = 256  # each URI, and each "xmlns:prefix"


def file_digest(path: Path) -> str:
    """Return the ``sha256:`` digest of the exact bytes of ``path``."""
    # Read in chunks: a copy is hashed before its size is checked.
    with Path(path).open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def canonical_digest(path: Path) -> str:
    """Return the ``sha256:`` digest of the canonical XML form of ``path``."""
    canonical = canonicalize(from_file=str(path), with_comments=False, strip_text=True)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _LimitError(Exception):
    """The XML is over a limit of ``has_doctype``; the message names it."""


def has_doctype(path: Path, limited: bool = False) -> bool:
    """Return whether the XML in ``path`` has a ``<!DOCTYPE>`` declaration.

    This asks expat. ElementTree passes a DOCTYPE to its target, but without
    the C accelerator (``_elementtree``) it passes only a DOCTYPE that has an
    external identifier. A DOCTYPE with only an internal subset is not passed.

    With ``limited``, the same pass raises ``_LimitError`` as soon as the XML is
    over ``MAX_COPY_DEPTH``, ``MAX_COPY_NAMESPACES`` or
    ``MAX_COPY_NAMESPACE_CHARS``. It also raises at the start of a DOCTYPE, so
    that expat never applies the attribute defaults and entities of a DTD.
    """
    found = False

    def start_doctype(name, system, public, has_internal_subset):
        nonlocal found
        if limited:
            raise _LimitError("has a <!DOCTYPE> declaration")
        found = True

    depth = 0
    namespaces = 0

    def start_element(name, attributes):
        nonlocal depth, namespaces
        depth += 1
        if depth > MAX_COPY_DEPTH:
            raise _LimitError("is too large or too deeply nested")
        for key, value in attributes.items():
            if key.partition(":")[0] != "xmlns":
                continue
            namespaces += 1
            if namespaces > MAX_COPY_NAMESPACES:
                raise _LimitError("has too many namespace declarations")
            if max(len(key), len(value)) > MAX_COPY_NAMESPACE_CHARS:
                raise _LimitError("has a namespace declaration that is too long")

    def end_element(name):
        nonlocal depth
        depth -= 1

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = start_doctype
    if limited:
        parser.StartElementHandler = start_element
        parser.EndElementHandler = end_element
    parser.Parse(Path(path).read_bytes(), True)
    return found


def asset_names(root: Path = ROOT) -> list[str]:
    """Return the repository-relative name of every asset SVG, sorted."""
    return sorted(
        path.relative_to(root).as_posix()
        for directory in ASSET_DIRS
        for path in (root / directory).glob("*.svg")
    )


class _ManifestBuildError(ValueError):
    """Error raised while building a manifest, carrying the failing path."""

    def __init__(self, path: Path, reason: object) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"{path}: {reason}")


def _asset_digests(path: Path) -> tuple[str, str]:
    try:
        exact = file_digest(path)
        doctype = has_doctype(path)
        canonical = "" if doctype else canonical_digest(path)
    except (OSError, ParseError, expat.ExpatError, ValueError, LookupError) as error:
        raise _ManifestBuildError(path, error) from error
    if doctype:
        raise _ManifestBuildError(path, "has a <!DOCTYPE> declaration")
    return exact, canonical


def build_manifest(root: Path = ROOT) -> dict:
    """Return the manifest for the assets under ``root``.

    ``schema_version``, ``source`` and any other top-level keys are kept from
    the existing manifest; only the two digest maps are recomputed.
    """
    manifest_path = root / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise _ManifestBuildError(manifest_path, error) from error
    if not isinstance(manifest, dict):
        raise _ManifestBuildError(manifest_path, "manifest is not a JSON object")

    # An incomplete checkout or a wrong root must not empty the digest maps.
    for directory in ASSET_DIRS:
        if not (root / directory).is_dir():
            raise _ManifestBuildError(root / directory, "asset directory is missing")
    names = asset_names(root)
    if not names:
        raise _ManifestBuildError(root, "no SVG assets found")

    assets: dict[str, str] = {}
    canonical_assets: dict[str, str] = {}
    for name in names:
        assets[name], canonical_assets[name] = _asset_digests(root / name)
    manifest["assets"] = assets
    manifest["canonical_assets"] = canonical_assets
    return manifest


def render_manifest(manifest: dict) -> str:
    return json.dumps(manifest, indent=2) + "\n"


def verify_copy(manifest: dict, asset: str, copy: Path) -> tuple[bool, str]:
    """Check one vendored ``copy`` against manifest entry ``asset``.

    Returns ``(ok, detail)``. ``detail`` is ``"exact"`` or ``"canonical"`` on
    success, or the reason for the failure.
    """
    exact = manifest.get("assets", {})
    canonical = manifest.get("canonical_assets", {})
    if asset not in exact and asset not in canonical:
        return False, "not in manifest"
    # Not is_file(): it hides a PermissionError from Python 3.14 and raises it before.
    try:
        mode = Path(copy).stat().st_mode
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return False, f"{copy} does not exist"
    except OSError as error:
        return False, f"{copy} cannot be read: {error}"
    if stat.S_ISDIR(mode):
        return False, f"{copy} is a directory, not a file"
    if not stat.S_ISREG(mode):
        return False, f"{copy} is not a regular file"
    try:
        if exact.get(asset) == file_digest(copy):
            return True, "exact"
    except OSError as error:
        return False, f"{copy} cannot be read: {error}"
    if asset in canonical:
        try:
            if Path(copy).stat().st_size > MAX_COPY_BYTES:
                return False, f"{copy} is too large or too deeply nested"
            # Raises on a limit, and on a DOCTYPE: canonical form drops it, and
            # the contract suite forbids it.
            has_doctype(copy, limited=True)
            digest = canonical_digest(copy)
        except _LimitError as error:
            return False, f"{copy} {error}"
        except OSError as error:
            return False, f"{copy} cannot be read: {error}"
        except (ParseError, expat.ExpatError, ValueError, LookupError) as error:
            return False, f"{copy} is not parseable XML: {error}"
        if canonical[asset] == digest:
            return True, "canonical"
    return False, "content differs from the manifest"


def load_manifest(path: Path) -> dict:
    """Return the manifest in ``path``.

    Raises ``ValueError`` (with a message fit to print) when the file cannot be
    read, is not JSON, or does not have the shape ``verify_copy`` relies on.
    """
    try:
        manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read manifest {path}: {error}") from error
    # JSONDecodeError, UnicodeDecodeError, and RecursionError for deep nesting.
    except (ValueError, RecursionError) as error:
        raise ValueError(f"manifest {path} is not valid JSON: {error}") from error
    if not isinstance(manifest, dict):
        raise ValueError(f"manifest {path} is not a JSON object")
    for key in ("assets", "canonical_assets"):
        if not isinstance(manifest.get(key, {}), dict):
            raise ValueError(f"manifest {path}: {key!r} is not a JSON object")
    return manifest


def _parse_pair(value: str) -> tuple[str, Path]:
    asset, separator, copy = value.partition("=")
    if not separator or not asset or not copy:
        raise argparse.ArgumentTypeError(f"expected ASSET=FILE, got {value!r}")
    return asset, Path(copy)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    update = commands.add_parser("update", help=f"rewrite {MANIFEST_NAME} from the SVG files")
    update.add_argument("--root", type=Path, default=ROOT, help="branding checkout")

    verify = commands.add_parser("verify", help="verify vendored copies against the manifest")
    verify.add_argument(
        "--manifest", type=Path, default=ROOT / MANIFEST_NAME, help="manifest to verify against"
    )
    verify.add_argument(
        "pairs", nargs="+", type=_parse_pair, metavar="ASSET=FILE",
        help="manifest asset name and the local copy of it",
    )

    args = parser.parse_args(argv)

    if args.command == "update":
        path = args.root / MANIFEST_NAME
        try:
            rendered = render_manifest(build_manifest(args.root))
            path.write_text(rendered, encoding="utf-8")
        except _ManifestBuildError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        except (OSError, ParseError, expat.ExpatError, ValueError, LookupError) as error:
            print(f"error: {path}: {error}", file=sys.stderr)
            return 2
        return 0

    try:
        manifest = load_manifest(args.manifest)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    failed = False
    for asset, copy in args.pairs:
        ok, detail = verify_copy(manifest, asset, copy)
        print(f"{'ok' if ok else 'FAIL'}: {asset} = {copy} ({detail})")
        failed |= not ok
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
