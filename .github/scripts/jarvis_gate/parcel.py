"""Carries a check's private results to the verdict, which runs on another machine.

This repository is public, and so are its logs and its artifacts. Failure details,
coverage and screenshots come from private source, so they travel through the PRIVATE
repository: packed, stored there as a loose git object (on no branch), and only the
object's id, which says nothing, is passed on as a public artifact.

    GH_TOKEN=... python3 -I parcel.py send DIR ID_FILE        pack DIR, write the id
    GH_TOKEN=... python3 -I parcel.py receive IDS_DIR OUT_DIR unpack each id into
                                                              OUT_DIR/<artifact name>/

The content comes from a machine that ran the pull request's code, so unpacking takes
plain files only, from an expected list of names, and limits their size.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import List, Sequence

MAX_PACKED = 30 * 1024 * 1024
MAX_FILE = 60 * 1024 * 1024
MAX_FILES = 400
RETRY_WAITS = (3, 10, 20)  # seconds
_NAME = re.compile(r"(?:logs/[A-Za-z0-9_]+\.log|screenshots/[^/\\]+\.png|failures\.md|"
                   r"(?:python|dart)-coverage\.(?:xml|info)|timings\.(?:xml|json))\Z")
_ID = re.compile(r"[0-9a-f]{40}\Z")


def pack(folder: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()):
            name = path.relative_to(folder).as_posix()
            if _NAME.match(name) and path.stat().st_size <= MAX_FILE:
                tar.add(path, arcname=name, recursive=False)
    return buffer.getvalue()


def unpack(data: bytes, out: Path) -> List[str]:
    names: List[str] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            if len(names) >= MAX_FILES:
                break
            if not member.isreg() or not _NAME.match(member.name) or member.size > MAX_FILE:
                continue
            source = tar.extractfile(member)
            if source is None:
                continue
            target = out / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read(MAX_FILE))
            names.append(member.name)
    return names


def _gh(*args: str) -> str:
    """One GitHub call, tried again after a hiccup: it must not turn a good check red."""
    for wait in (*RETRY_WAITS, None):
        try:
            return subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=120).stdout
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if wait is None:
                raise
            time.sleep(wait)
    raise AssertionError("unreachable")


def send(repo: str, folder: Path, id_file: Path) -> None:
    data = pack(folder)
    if len(data) > MAX_PACKED:
        raise SystemExit("The results are too large to pass on.")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as body:
        json.dump({"encoding": "base64", "content": base64.b64encode(data).decode("ascii")}, body)
    try:
        sha = _gh("-X", "POST", f"repos/{repo}/git/blobs", "--input", body.name, "--jq", ".sha").strip()
    finally:
        os.unlink(body.name)
    if not _ID.match(sha):
        raise SystemExit("The private repository returned no id.")
    id_file.write_text(sha + "\n", encoding="ascii")


def receive(repo: str, ids: Path, out: Path) -> None:
    for id_file in sorted(ids.rglob("parcel-id")):
        part = id_file.parent.name
        sha = id_file.read_text(encoding="ascii", errors="replace").strip()
        if not _ID.match(sha):
            print(f"{part}: no usable id")
            continue
        try:
            content = _gh(f"repos/{repo}/git/blobs/{sha}", "--jq", ".content")
            count = len(unpack(base64.b64decode(content), out / part))
            print(f"{part}: {count} file(s)")
        except (subprocess.SubprocessError, tarfile.TarError, OSError, ValueError, EOFError) as exc:
            print(f"{part}: could not be read ({type(exc).__name__})")


def main(argv: Sequence[str]) -> int:
    if len(argv) != 3 or argv[0] not in ("send", "receive"):
        print(__doc__, file=sys.stderr)
        return 2
    repo = os.environ["PRIVATE_REPO"]
    (send if argv[0] == "send" else receive)(repo, Path(argv[1]), Path(argv[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
