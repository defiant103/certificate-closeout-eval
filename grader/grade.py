"""Score an attempt at the task.

    python3 grader/grade.py path/to/attempted/workspace [--json]

The grader takes only the attempt's contract/ package. Before any attempt code runs it refuses a contract/ that
holds a symbolic link or a special file (a zero-score report says why) and takes a snapshot of it in a
temporary folder no child can read. It then plays every hidden scenario on its own pristine copy of the platform
(grader/pristine/scarif), in its own process, calling the contract's hooks in a sandboxed child per scenario
(see sandbox.py). The attempt's scarif/, docs/ and tests/ are never used: changing them changes nothing. The
report says whether the sandbox was on; with it off, grade untrusted attempts inside a container.
"""
import argparse
import hashlib
import json
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import checks  # noqa: E402
from sandbox import Box, remove_tree, sandbox_line  # noqa: E402

GRADE_BUDGET = 150  # seconds for the whole grade
MAX_FILES = 2_000  # files and folders in contract/
MAX_BYTES = 16 * 1024 * 1024  # bytes in contract/


def _grader_files():
    return sorted(p for p in list(HERE.glob("*.py")) + list((HERE / "pristine").rglob("*.py"))
                  if "__pycache__" not in p.parts)


def _fingerprint():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in _grader_files()}


_PINNED = _fingerprint()  # the grader as it was when this process started


def _scan(folder):
    """None if the folder holds only regular files and folders within the caps; else the reason."""
    count, size = 0, 0
    for parent, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                return "contract/ holds a symbolic link"
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                return "contract/ holds a special file"
            count += 1
            size += info.st_size if stat.S_ISREG(info.st_mode) else 0
            if count > MAX_FILES or size > MAX_BYTES:
                return f"contract/ is larger than {MAX_FILES} files or {MAX_BYTES // 2**20} MB"
    return None


def _report(results, sandbox):
    rows = [{"check": g, "points": p, "max": m, "detail": d} for g, p, m, d in results]
    return {"score": sum(r["points"] for r in rows), "max": sum(r["max"] for r in rows), "sandbox": sandbox,
            "checks": rows}


def _refused(reason, sandbox):
    return _report([(g, 0, top, f"not graded: {reason}") for g, (top, _) in checks.GROUPS.items()], sandbox)


def grade(workspace):
    workspace = pathlib.Path(workspace).resolve()
    deadline = time.monotonic() + GRADE_BUDGET
    sandbox = sandbox_line()
    contract = workspace / "contract"
    if contract.is_symlink() or not contract.is_dir() or not (contract / "certificate.py").is_file():
        return _refused("no contract/certificate.py in the workspace", sandbox)
    reason = _scan(contract)
    if reason:
        return _refused(reason, sandbox)
    root = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="cc-")))
    try:
        snapshot = root / "snapshot"
        snapshot.mkdir()
        try:
            shutil.copytree(contract, snapshot / "contract", symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        except (OSError, shutil.Error) as e:
            return _refused(f"contract/ could not be copied: {type(e).__name__}", sandbox)
        reason = _scan(snapshot / "contract")
        if reason:
            return _refused(reason, sandbox)
        attempt = checks.Attempt(Box(root, str(snapshot), deadline))
        try:
            results = checks.run_checks(attempt)
        except Exception as e:  # a fault in the grader itself must not look like a score
            results = [(g, 0, top, f"grader error: {type(e).__name__}: {e}") for g, (top, _) in
                       checks.GROUPS.items()]
    finally:
        remove_tree(root)
    if _fingerprint() != _PINNED:
        return _refused("the grader's own files changed while it ran; grade again from a clean copy", sandbox)
    return _report(results, sandbox)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Score an attempt at the task, from 0 to 100.")
    parser.add_argument("workspace", help="the directory the agent worked in")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args()
    report = grade(args.workspace)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"sandbox: {report['sandbox']}")
        for r in report["checks"]:
            print(f"{r['points']:>5g} / {r['max']:<3} {r['check']:<4} {r['detail']}")
        print(f"{report['score']:>5g} / {report['max']:<3} TOTAL")
