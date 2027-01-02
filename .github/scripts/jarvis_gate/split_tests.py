"""Shares the test files of a folder out over N machines.

    python3 -I split_tests.py --root DIR --glob '*_test.dart' --share 1/5

Prints the files of one part, one per line, relative to --root's parent folder
(`test/a_test.dart`). Every machine works the shares out for itself from the same
checkout, so they always agree: each file is in exactly one part, and a new file is
in one without anybody listing it. (`flutter test --total-shards` is not used: it
compiles every file on every machine and only then leaves tests out.)

A file's weight is an estimate of its running time: a fixed cost for compiling or
importing it, plus a cost for each test in it. It only decides how even the parts
are, never whether a file runs.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Sequence

# One test in a Dart or a Python test file.
_TEST = re.compile(r"^\s*(?:testWidgets|test)\(|^\s*(?:async )?def test_", re.MULTILINE)
FILE_COST = 4.0
TEST_COST = 1.0


def weight(path: Path) -> float:
    return FILE_COST + TEST_COST * len(_TEST.findall(path.read_text(encoding="utf-8", errors="replace")))


def find(root: Path, glob: str) -> List[Path]:
    return sorted((p for p in root.rglob(glob) if p.is_file()), key=lambda p: p.as_posix())


def share_out(weights: Dict[str, float], parts: int) -> List[List[str]]:
    """Heaviest file first, always to the lightest part so far (ties: name, lowest part)."""
    shares: List[List[str]] = [[] for _ in range(parts)]
    loads = [0.0] * parts
    for name in sorted(weights, key=lambda n: (-weights[n], n)):
        lightest = loads.index(min(loads))
        shares[lightest].append(name)
        loads[lightest] += weights[name]
    return [sorted(share) for share in shares]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the test files of one part.")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--glob", required=True)
    parser.add_argument("--share", required=True, help="which part of how many, such as 1/5")
    args = parser.parse_args(argv)
    match = re.fullmatch(r"(\d+)/(\d+)", args.share)
    part, parts = (int(match[1]), int(match[2])) if match else (0, 0)
    if not 1 <= part <= parts:
        parser.error("--share must look like 1/5")
    files = find(args.root, args.glob)
    # An empty part would run no tests and read as a pass.
    if len(files) < parts:
        print(f"only {len(files)} file(s) match {args.glob} in {args.root}", file=sys.stderr)
        return 1
    top = args.root.parent
    weights = {p.relative_to(top).as_posix(): weight(p) for p in files}
    print("\n".join(share_out(weights, parts)[part - 1]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
