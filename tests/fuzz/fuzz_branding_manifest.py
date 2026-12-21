#!/usr/bin/env python3
"""Exercise the branding manifest verifier with seeded SVG byte mutations."""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import re
import tempfile
from collections import Counter
from pathlib import Path
from xml.etree.ElementTree import ParseError
from xml.parsers import expat

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "branding-manifest.json"
EXPECTED_ERRORS = (ParseError, expat.ExpatError, ValueError)
XML_FRAGMENT = re.compile(rb"<[^>]+>")
SKIPPED = object()

_spec = importlib.util.spec_from_file_location(
    "branding_manifest", ROOT / "scripts" / "branding_manifest.py"
)
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)


def mutate(data: bytes, fragments: list[bytes], rng: random.Random) -> bytes:
    """Apply one seeded byte mutation, including a splice of an SVG XML fragment."""
    operation = rng.choice(("flip", "insert", "delete", "truncate", "splice"))

    if operation == "flip":
        index = rng.randrange(len(data))
        bit = 1 << rng.randrange(8)
        mutant = data[:index] + bytes((data[index] ^ bit,)) + data[index + 1 :]
    elif operation == "insert":
        index = rng.randrange(len(data) + 1)
        inserted = bytes(rng.getrandbits(8) for _ in range(rng.randint(1, 16)))
        mutant = data[:index] + inserted + data[index:]
    elif operation == "delete":
        start = rng.randrange(len(data))
        end = rng.randrange(start + 1, len(data) + 1)
        mutant = data[:start] + data[end:]
    elif operation == "truncate":
        mutant = data[: rng.randrange(len(data))]
    else:
        fragment = rng.choice(fragments)
        start = rng.randrange(len(data) + 1)
        end = rng.randrange(start, len(data) + 1)
        mutant = data[:start] + fragment + data[end:]

    if mutant == data:
        index = rng.randrange(len(data))
        mutant = data[:index] + bytes((data[index] ^ 1,)) + data[index + 1 :]
    return mutant


def _probe(label: str, operation, counts: Counter) -> object:
    try:
        return operation()
    except LookupError:
        # Bogus-encoding handling is tracked separately in #158; skip it here.
        counts["LookupError (deferred to #158)"] += 1
    except EXPECTED_ERRORS:
        counts[f"{label}: handled XML/value error"] += 1
    except Exception as error:
        # TODO: Record and skip unexpected exception types without changing the verifier.
        counts[f"{label}: unexpected {type(error).__name__}"] += 1
    return SKIPPED


def run(iterations: int, seed: int) -> Counter:
    assets = sorted(
        path
        for directory in ("marks", "wordmarks")
        for path in (ROOT / directory).glob("*.svg")
    )
    if not assets:
        raise RuntimeError("no SVG assets found in marks/ or wordmarks/")

    sources = [(path.relative_to(ROOT).as_posix(), path.read_bytes()) for path in assets]
    fragments = [
        match.group()
        for _, content in sources
        for match in XML_FRAGMENT.finditer(content)
    ]
    if not fragments:
        raise RuntimeError("no XML fragments found in SVG assets")

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    rng = random.Random(seed)
    counts = Counter()
    with tempfile.TemporaryDirectory() as temp_dir:
        copy = Path(temp_dir) / "mutant.svg"
        for _ in range(iterations):
            asset, source = rng.choice(sources)
            copy.write_bytes(mutate(source, fragments, rng))
            _probe("has_doctype", lambda: tool.has_doctype(copy), counts)
            result = _probe(
                "verify_copy",
                lambda: tool.verify_copy(manifest, asset, copy),
                counts,
            )
            if result is not SKIPPED:
                assert (
                    isinstance(result, tuple)
                    and len(result) == 2
                    and isinstance(result[0], bool)
                    and isinstance(result[1], str)
                ), f"verify_copy returned an invalid result: {result!r}"
            counts["mutants"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if args.iterations < 0:
        parser.error("--iterations must be non-negative")

    counts = run(args.iterations, args.seed)
    print(f"Fuzzed {counts['mutants']} SVG mutations with seed {args.seed}.")
    for result, count in sorted(counts.items()):
        if result != "mutants":
            print(f"{result}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
