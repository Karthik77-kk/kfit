"""The logic of the KFit app's side-by-side checks (kfit-verify.yml).

    gate.py run --stage "flutter test" -- COMMAND...   run a check; explain it when it fails
    gate.py coverage --share 1/4 --files N             pack this machine's coverage
    gate.py verdict PARTS_DIR                          one state for all checks
    gate.py explain PARTS_DIR                          every failure, in one place

This repository is public, and so are its logs and artifacts. What travels between the
machines is therefore only what the public log shows anyway (the redacted failure text)
and numbers: coverage is handed over as line numbers of "file 17", never with a path.

Who reads the result: branch protection reads the commit status, and JARVIS reads the log
of the failed jobs (its fix prompt takes the last 150 lines of it). The verdict is the last
job, so what `explain` prints is what JARVIS gets.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

MAX_LINES = 120          # what the one-machine gate prints of a failure
MAX_NAMES = 40
MAX_BLOCK = 25           # of one failing test
MIN_TAIL = 15
SHARES = 4

# Check -> the output of the guards job that may leave it out.
PLANNED = {"analyze": "code", "tests": "code", "android": "android"}

_REDACT = [
    (re.compile(r"/home/runner/work/[^/\s]+/[^/\s]+/(?:app/)?"), ""),
    (re.compile(r"ghp_[A-Za-z0-9]{36}"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{40,}"), "[REDACTED_PAT]"),
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"Bearer [A-Za-z0-9._-]{20,}"), "Bearer [REDACTED]"),
]
_COMMAND = re.compile(r"^\s*::([a-z-]+)(?: [^:]*)?::")


def clean(line: str) -> str:
    """One line, fit for a public log: no runner paths or credentials, and no command to the
    runner (a test may print "::stop-commands::") except a plain error, warning or notice."""
    line = line.rstrip("\r\n")
    for pattern, instead in _REDACT:
        line = pattern.sub(instead, line)
    match = _COMMAND.match(line)
    if match and match.group(1) in ("group", "endgroup"):
        return line[match.end():]
    if match and match.group(1) not in ("error", "warning", "notice"):
        return " " + line.strip().replace("::", ": :")
    return line


def failing_tests(lines: Sequence[str]) -> Tuple[List[str], List[List[str]]]:
    """(names, blocks) of the failing tests in a `flutter test` log. On GitHub, Flutter prints
    a failing test as a "::group::❌ name" block, often thousands of lines before the end."""
    names: List[str] = []
    blocks: List[List[str]] = []
    block: List[str] | None = None
    for line in lines:
        if line.startswith("::group::"):
            block = None
            if line.startswith("::group::❌"):
                names.append(line[len("::group::"):].strip())
                block = [names[-1]]
                blocks.append(block)
        elif line.startswith("::endgroup::"):
            block = None
        elif block is not None:
            block.append(line)
        elif line.startswith("❌ "):
            names.append(line.strip())
    return names, blocks


def describe(text: str) -> Tuple[List[str], List[str]]:
    """(names of the failing tests, the failure in at most MAX_LINES lines, most telling first)."""
    lines = text.splitlines()
    names, blocks = failing_tests(lines)
    told: List[str] = []
    for block in blocks:
        kept = [l for l in block if l.strip()]
        if len(kept) > MAX_BLOCK:
            kept = kept[:MAX_BLOCK - 1] + [f"[... {len(kept) - MAX_BLOCK + 1} more lines]"]
        if len(told) + len(kept) > MAX_LINES - MIN_TAIL:
            told.append("[... more failing tests, see their names above]")
            break
        told += kept
    found = [l for l in lines if re.match(r"\s*(error|warning) (•|-) ", l)]
    if found:
        told += [f"Analyzer errors and warnings ({len(found)}):", *found[:MAX_NAMES]]
    if told:
        told.append("Last lines of the output:")
    tail = lines[-max(MIN_TAIL, MAX_LINES - len(told)):]
    return [clean(n) for n in names], [clean(l) for l in (*told, *tail)]


def name_list(names: Sequence[str]) -> List[str]:
    if not names:
        return []
    more = [f"  [... {len(names) - MAX_NAMES} more]"] if len(names) > MAX_NAMES else []
    return [f"Failing tests ({len(names)}):", *(f"  {n}" for n in names[:MAX_NAMES]), *more]


def run(stage: str, command: Sequence[str], handover: Path) -> int:
    handover.mkdir(parents=True, exist_ok=True)
    log = handover.parent / "check.log"
    print(f"Running {stage}...", flush=True)
    with log.open("wb") as out:
        rc = subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
    text = log.read_text(encoding="utf-8", errors="replace")
    if rc == 0:
        counted = [l for l in text.splitlines() if re.search(r"\d+ tests? passed", l)]
        print(f"✅ {stage} passed" + (f" ({clean(counted[-1]).strip()})" if counted else ""))
        return 0
    names, told = describe(text)
    print("\n".join([*name_list(names), *told]))
    print(f"::error::Validation failed at {stage}.")
    (handover / "names.txt").write_text("\n".join(names), encoding="utf-8")
    (handover / "details.txt").write_text("\n".join(told), encoding="utf-8")
    return 1


# ── Coverage ────────────────────────────────────────────────────────────────

def read_lcov(text: str) -> Dict[str, Dict[int, bool]]:
    """{file: {line: was it run}}, without generated files (*.g.dart)."""
    files: Dict[str, Dict[int, bool]] = {}
    lines: Dict[int, bool] | None = None
    for row in text.splitlines():
        if row.startswith("SF:"):
            path = row[3:].strip().replace("\\", "/")
            lines = None if path.endswith(".g.dart") else files.setdefault(path, {})
        elif row.startswith("DA:") and lines is not None:
            number, hits = row[3:].split(",")[:2]
            lines[int(number)] = lines.get(int(number), False) or int(hits) > 0
    return files


def pack_coverage(share: str, count: int, root: Path, out: Path) -> None:
    """Coverage of this machine as numbers only. A file is its place in the sorted list of
    lib's Dart files, which is the same on every machine: they all have the same commit."""
    place = {p.relative_to(root).as_posix(): i
             for i, p in enumerate(sorted((root / "lib").rglob("*.dart"), key=lambda p: p.as_posix()))}
    tests = sum(1 for p in (root / "test").rglob("*_test.dart") if p.is_file())
    files: Dict[int, List[List[int]]] = {}
    for path, lines in read_lcov((root / "coverage" / "lcov.info").read_text(encoding="utf-8")).items():
        if path not in place:
            raise SystemExit("::error::The coverage report names a file that is not in lib/.")
        files[place[path]] = [sorted(n for n, hit in lines.items() if hit),
                              sorted(n for n, hit in lines.items() if not hit)]
    out.mkdir(parents=True, exist_ok=True)
    (out / "coverage.json").write_text(json.dumps(
        {"share": share, "tests": count, "of": tests, "sources": len(place), "files": files}), encoding="utf-8")
    print(f"Part {share}: {count} of {tests} test files.")


def merge_coverage(parts: Iterable[Dict[str, Any]]) -> Tuple[int, int]:
    """(lines run, lines in all) over every machine. A line counts once, and as run when any
    machine ran it: how Flutter adds up its own test files when one machine has them all.
    Adding up each report's totals would count a file once per machine."""
    lines: Dict[Tuple[int, int], bool] = {}
    for part in parts:
        for file, (hit, missed) in part["files"].items():
            for number in hit:
                lines[(int(file), int(number))] = True
            for number in missed:
                lines.setdefault((int(file), int(number)), False)
    return sum(lines.values()), len(lines)


def judge_coverage(parts: Sequence[Dict[str, Any]], floor: float) -> Tuple[str, str]:
    """(state, sentence). "error" when the numbers are incomplete: that says nothing about the code."""
    shares = sorted(str(p.get("share")) for p in parts)
    if shares != [f"{i}/{SHARES}" for i in range(1, SHARES + 1)]:
        return "error", f"Coverage is incomplete: got the parts {', '.join(shares) or 'none'}."
    if len({(p["of"], p["sources"]) for p in parts}) != 1 or sum(p["tests"] for p in parts) != parts[0]["of"]:
        return "error", "The test machines did not share out the test files completely."
    hit, total = merge_coverage(parts)
    # Rounded to one decimal before it is compared, as the one-machine gate does.
    percent = "%.1f" % (hit / total * 100) if total else "0"
    if float(percent) < floor:
        return "failure", (f"Coverage floor failed ({percent}% < {floor:g}%)\n"
                           f"Line coverage is {percent}%, which is below the required floor of {floor:g}%.")
    return "success", f"Line coverage: {percent}% (floor {floor:g}%) hit {hit} of {total}"


# ── The verdict ─────────────────────────────────────────────────────────────

def judge(needs: Dict[str, Any], coverage: str) -> str:
    """success, failure or error. Green needs a reason: every check is there and passed, or
    the guards job passed and says with an explicit 'false' that the PR does not need it.
    "error" is not a verdict on the code (cancelled, out of time): the poll tries again."""
    guards = needs.get("guards") or {}
    results = {name: str((needs.get(name) or {}).get("result") or "missing") for name in ("guards", *PLANNED)}
    planned = guards.get("outputs") or {}
    for name, output in PLANNED.items():
        if results[name] == "skipped" and results["guards"] == "success" and planned.get(output) == "false":
            results[name] = "success"
    bad = {r for r in results.values() if r != "success"}
    if set(needs) - set(results) or bad - {"cancelled", "skipped"}:
        return "failure"
    if bad:
        return "error"
    if results["tests"] == "success" and (needs["tests"] or {}).get("result") == "success":
        return coverage if coverage in ("success", "error") else "failure"
    return "success"


def read_parts(folder: Path) -> List[Dict[str, Any]]:
    parts = []
    for path in sorted(folder.rglob("coverage.json")):
        try:
            part = json.loads(path.read_text(encoding="utf-8"))
            merge_coverage([part]), part["share"], int(part["tests"]), int(part["of"]), int(part["sources"])
            parts.append(part)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            print("A part of the coverage could not be read.", file=sys.stderr)
    return parts


def verdict(folder: Path) -> int:
    state, sentence = "failure", "The verdict could not be worked out."
    try:
        needs = json.loads(os.environ.get("NEEDS") or "{}")
        floor = float(os.environ["COVERAGE_MIN"])
        measured, sentence = "", ""
        if (needs.get("tests") or {}).get("result") == "success":
            measured, sentence = judge_coverage(read_parts(folder), floor)
        state = judge(needs, measured)
    except Exception as exc:  # never green by accident
        print(f"{type(exc).__name__} while working out the verdict.", file=sys.stderr)
    if sentence:
        (folder / "coverage.txt").write_text(sentence, encoding="utf-8")
    print(f"state={state}")
    return 0


def explain(folder: Path) -> int:
    """Every machine's failure, within MAX_LINES lines: names first, then the details."""
    names: List[str] = []
    told: List[Tuple[str, List[str], bool]] = []
    for part in sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []:
        title = part.name.split("-", 2)[-1]
        if (part / "details.txt").is_file():
            names += [n for n in (part / "names.txt").read_text(encoding="utf-8").splitlines() if n]
            told.append((title, (part / "details.txt").read_text(encoding="utf-8").splitlines(), True))
        elif (part / "step.txt").is_file():
            text = (part / "step.txt").read_text(encoding="utf-8", errors="replace")
            told.append((title, [clean(l) for l in text.splitlines()], False))
    coverage = folder / "coverage.txt"
    if coverage.is_file():
        print(coverage.read_text(encoding="utf-8"))
    print("\n".join(name_list([clean(n) for n in names])), end="\n" if names else "")
    room = MAX_LINES - min(len(names), MAX_NAMES) - 2 * len(told)
    for i, (title, lines, telling_first) in enumerate(told):
        share = max(MIN_TAIL, room // (len(told) - i))
        lines = [clean(l) for l in (lines[:share] if telling_first else lines[-share:])]
        room -= len(lines)
        print(f"── {title} ──")
        print("\n".join(lines))
    state = os.environ.get("STATE") or "failure"
    if state == "success":
        print("✅ All checks passed successfully!")
        return 0
    if not told and not coverage.is_file():
        print("No check left a failure behind: one was cancelled, ran out of time or never started.")
    print(f"::error::The checks did not pass ({state}).")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="The KFit app's side-by-side checks.")
    commands = parser.add_subparsers(dest="do", required=True)
    one = commands.add_parser("run")
    one.add_argument("--stage", required=True)
    one.add_argument("command", nargs=argparse.REMAINDER)
    one = commands.add_parser("coverage")
    one.add_argument("--share", required=True)
    one.add_argument("--files", required=True, type=int)
    for name in ("verdict", "explain"):
        commands.add_parser(name).add_argument("parts", type=Path)
    args = parser.parse_args(argv)
    if args.do in ("run", "coverage"):
        handover = Path(os.environ["RUNNER_TEMP"]) / "gate"
        if args.do == "run":
            return run(args.stage, args.command[args.command[:1] == ["--"]:], handover)
        pack_coverage(args.share, args.files, Path.cwd(), handover)
        return 0
    return verdict(args.parts) if args.do == "verdict" else explain(args.parts)


if __name__ == "__main__":
    sys.exit(main())
