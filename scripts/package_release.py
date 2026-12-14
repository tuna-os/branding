#!/usr/bin/env python3
"""Build a deterministic release tarball and SHA-256 checksum for a SemVer tag.

Usage, from the root of this repository:

    python3 scripts/package_release.py --tag v0.1.0 --output-dir dist
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SEMVER_TAG_RE = re.compile(
    r"^v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)

REQUIRED_FILES = (
    "LICENSE",
    "NOTICE",
    "README.md",
    "branding-manifest.json",
    "app-icon/SHA256SUMS",
    "scripts/branding_manifest.py",
)

ASSET_TREES = ("marks", "wordmarks", "app-icon")
SKIP_NAMES = frozenset({"__pycache__", ".DS_Store"})
SKIP_SUFFIXES = (".pyc", ".pyo")


def validate_tag(tag: str) -> str:
    """Validate and return a SemVer release tag such as ``v0.1.0``."""
    if not SEMVER_TAG_RE.fullmatch(tag):
        raise ValueError(
            f"invalid release tag {tag!r}: expected SemVer tag such as v0.1.0 or v0.1.0-rc.1"
        )
    return tag


def resolve_mtime(explicit_mtime: int | None = None) -> int:
    """Return the normalized archive timestamp from ``--mtime`` or ``SOURCE_DATE_EPOCH``."""
    if explicit_mtime is not None:
        if explicit_mtime < 0:
            raise ValueError(f"mtime must be non-negative, got {explicit_mtime}")
        return explicit_mtime
    env_epoch = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not env_epoch:
        return 0
    value = int(env_epoch)
    if value < 0:
        raise ValueError(f"SOURCE_DATE_EPOCH must be non-negative, got {value}")
    return value


def _should_skip(path: Path) -> bool:
    return (
        any(part in SKIP_NAMES for part in path.parts)
        or path.suffix in SKIP_SUFFIXES
    )


def collect_release_files(root: Path = ROOT) -> list[Path]:
    """Return sorted repository-relative paths to include in a release tarball."""
    root = Path(root)
    selected: dict[str, Path] = {}

    for rel in REQUIRED_FILES:
        candidate = root / rel
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError(f"missing required release file: {rel}")
        selected[rel] = Path(rel)

    for tree in ASSET_TREES:
        tree_root = root / tree
        if not tree_root.is_dir():
            raise ValueError(f"missing required asset directory: {tree}")
        count = 0
        for path in sorted(tree_root.rglob("*")):
            rel_path = path.relative_to(root)
            if _should_skip(rel_path):
                continue
            if path.is_symlink():
                raise ValueError(f"symlinks are not allowed in release assets: {rel_path}")
            if path.is_file():
                selected[rel_path.as_posix()] = rel_path
                count += 1
        if count == 0:
            raise ValueError(f"asset directory {tree} has no files")

    return [selected[key] for key in sorted(selected)]


def _add_directory_entry(
    archive: tarfile.TarFile, arc_dir: str, mtime: int, seen_dirs: set[str]
) -> None:
    if arc_dir in seen_dirs:
        return
    parent, _, _ = arc_dir.rpartition("/")
    if parent:
        _add_directory_entry(archive, parent, mtime, seen_dirs)
    info = tarfile.TarInfo(name=arc_dir)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = mtime
    archive.addfile(info)
    seen_dirs.add(arc_dir)


def build_release_archive(
    tag: str,
    root: Path = ROOT,
    output_dir: Path | None = None,
    mtime: int | None = None,
) -> tuple[Path, Path]:
    """Create ``tunaos-branding-<tag>.tar.gz`` and its ``.sha256`` sidecar."""
    validate_tag(tag)
    root = Path(root)
    dest_dir = Path(output_dir) if output_dir is not None else root / "dist"
    dest_dir.mkdir(parents=True, exist_ok=True)
    normalized_mtime = resolve_mtime(mtime)

    files = collect_release_files(root)
    prefix = f"tunaos-branding-{tag}"
    archive_name = f"{prefix}.tar.gz"
    archive_path = dest_dir / archive_name
    checksum_path = dest_dir / f"{archive_name}.sha256"

    with archive_path.open("wb") as raw_out:
        with gzip.GzipFile(
            filename="", mode="wb", compresslevel=9, fileobj=raw_out, mtime=0
        ) as gz_out:
            with tarfile.open(fileobj=gz_out, mode="w", format=tarfile.PAX_FORMAT) as archive:
                seen_dirs: set[str] = set()
                _add_directory_entry(archive, prefix, normalized_mtime, seen_dirs)
                for rel_path in files:
                    arc_name = f"{prefix}/{rel_path.as_posix()}"
                    parent, _, _ = arc_name.rpartition("/")
                    if parent:
                        _add_directory_entry(archive, parent, normalized_mtime, seen_dirs)
                    data = (root / rel_path).read_bytes()
                    info = tarfile.TarInfo(name=arc_name)
                    info.type = tarfile.REGTYPE
                    info.size = len(data)
                    info.mode = 0o644
                    info.uid = 0
                    info.gid = 0
                    info.uname = "root"
                    info.gname = "root"
                    info.mtime = normalized_mtime
                    archive.addfile(info, io.BytesIO(data))

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path.write_text(f"{digest}  {archive_name}\n", encoding="utf-8")
    return archive_path, checksum_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--validate-tag", help="validate a SemVer release tag and exit")
    parser.add_argument("--tag", help="SemVer release tag (for example v0.1.0)")
    parser.add_argument("--root", type=Path, default=ROOT, help="branding checkout")
    parser.add_argument("--output-dir", type=Path, default=None, help="output directory")
    parser.add_argument(
        "--mtime", type=int, default=None, help="normalized Unix timestamp for archive entries"
    )
    args = parser.parse_args(argv)

    if args.validate_tag is not None:
        try:
            validate_tag(args.validate_tag)
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 2
        return 0

    if not args.tag:
        parser.error("--tag is required unless --validate-tag is given")

    try:
        archive_path, checksum_path = build_release_archive(
            tag=args.tag,
            root=args.root,
            output_dir=args.output_dir,
            mtime=args.mtime,
        )
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"wrote {archive_path}")
    print(f"wrote {checksum_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
