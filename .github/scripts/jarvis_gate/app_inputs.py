"""Leaves only what the app's checks are known to read in a JARVIS checkout.

    python3 -I app_inputs.py CHECKOUT

A PR that does not touch those files skips the app's checks. That is only safe when the
list is complete, so it is enforced here: every other file is removed before the checks
run, and a test that reads one more file fails at once, in the PR that adds it. The list
is APP_INPUTS in the PR's own service/scripts/gate_plan.py (read, never run), because
the PR that adds such a test also adds the file to the list. Once merged, the same list
decides what later PRs may skip.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Sequence

LIST_FILE = "service/scripts/gate_plan.py"


def read_list(source: str) -> Optional[List[str]]:
    """The strings of APP_INPUTS, or None when the file has no such list."""
    names: Dict[str, str] = {}
    for node in ast.parse(source).body:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
            continue
        name, value = node.targets[0].id, node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            names[name] = value.value
        elif name == "APP_INPUTS" and isinstance(value, (ast.Tuple, ast.List)):
            return [names[e.id] if isinstance(e, ast.Name) else str(ast.literal_eval(e)) for e in value.elts]
    return None


def prune(checkout: Path, keep: Sequence[str]) -> int:
    kept = [PurePosixPath(k) for k in keep]
    removed = 0
    for folder, subfolders, files in os.walk(checkout):
        here = PurePosixPath(Path(folder).relative_to(checkout).as_posix())
        if here == PurePosixPath("."):
            subfolders[:] = [s for s in subfolders if s != ".git"]
        if any(k == here or k in here.parents for k in kept):
            subfolders[:] = []
            continue
        for name in files:
            if (here / name) not in kept:
                os.unlink(os.path.join(folder, name))
                removed += 1
    return removed


def main(argv: Sequence[str]) -> int:
    checkout = Path(argv[0])
    try:
        keep = read_list((checkout / LIST_FILE).read_text(encoding="utf-8"))
    except OSError:
        keep = None
    if not keep:
        print("This commit has no list of what the app's checks read; nothing removed.")
        return 0
    print(f"Kept {len(keep)} path(s), removed {prune(checkout, keep)} other file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
