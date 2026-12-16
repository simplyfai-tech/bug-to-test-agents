"""The bench: a deterministic fail-to-pass validator. No LLM.

A regression test is only worth keeping if it FAILS on the code before the fix and PASSES on the code
with the fix. The bench checks that by checking out both commits of the target repo, writing the
candidate test files into each, and running pytest.

Outcomes per run: passed | failed (assertions) | error (collection/import error) | no_tests | timeout.
valid = (before == failed) and (after == passed). An import error before the fix does not count: a test that
cannot even load on the old code proves nothing about the bug.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = ROOT / ".work" / "cantools"


@dataclass
class RunResult:
    outcome: str
    passed: int = 0
    failed: int = 0
    errors: int = 0
    tail: str = ""


@dataclass
class F2P:
    before: RunResult
    after: RunResult
    valid: bool = field(init=False)

    def __post_init__(self):
        self.valid = self.before.outcome == "failed" and self.after.outcome == "passed"

    def summary(self) -> str:
        return (f"before fix: {self.before.outcome} ({self.before.failed} failed, {self.before.passed} passed); "
                f"after fix: {self.after.outcome} ({self.after.failed} failed, {self.after.passed} passed)")


class Bench:
    def __init__(self, repo: Path = DEFAULT_REPO, python: str = sys.executable, timeout: int = 300):
        self.repo, self.python, self.timeout = Path(repo), python, timeout

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout

    def checkout(self, sha: str) -> None:
        self.git("checkout", "-qf", sha)
        self.git("clean", "-qfd", "tests")  # drop test files written for a previous run

    def run(self, sha: str, files: dict[str, str | bytes], targets: list[str], select: list[str] | None = None) -> RunResult:
        self.checkout(sha)
        for rel, content in files.items():
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content if isinstance(content, bytes) else content.encode())
        cmd = [self.python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-header", "--color=no", "-rN", *targets]
        if select:
            cmd += ["-k", " or ".join(select)]
        try:
            r = subprocess.run(cmd, cwd=self.repo, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return RunResult("timeout")
        out = r.stdout + r.stderr
        last = out.strip().splitlines()[-1] if out.strip() else ""
        counts = {k: 0 for k in ("passed", "failed", "error")}
        for part in last.replace("=", "").split(","):
            bits = part.strip().split()
            if len(bits) >= 2 and bits[0].isdigit():
                key = bits[1].rstrip("s")
                if key in counts:
                    counts[key] = int(bits[0])
        if r.returncode == 0:
            outcome = "passed"
        elif r.returncode == 5:
            outcome = "no_tests"
        elif counts["failed"] and not counts["error"]:
            outcome = "failed"
        else:
            outcome = "error"
        return RunResult(outcome, counts["passed"], counts["failed"], counts["error"], out[-2500:])

    def fail_to_pass(self, before_sha: str, after_sha: str, files: dict[str, str | bytes], targets: list[str],
                     select: list[str] | None = None) -> F2P:
        return F2P(self.run(before_sha, files, targets, select), self.run(after_sha, files, targets, select))

    def show(self, sha: str, path: str) -> bytes:
        return subprocess.run(["git", "-C", str(self.repo), "show", f"{sha}:{path}"], capture_output=True, check=True).stdout

    def exists(self, sha: str, path: str) -> bool:
        return subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", f"{sha}:{path}"],
                              capture_output=True).returncode == 0

    def conventions_file(self, sha: str, test_module: str) -> str | None:
        """The test module itself if it exists before the fix; otherwise (the fix added a new test file)
        the existing test file whose name shares the longest prefix with it."""
        if self.exists(sha, test_module):
            return test_module
        names = self.git("ls-tree", "--name-only", sha, "tests/").split()
        names = [n for n in names if n.startswith("tests/test_") and n.endswith(".py")]
        if not names:
            return None
        def common(n: str) -> int:
            return next((i for i, (a, b) in enumerate(zip(n, test_module)) if a != b), min(len(n), len(test_module)))
        return max(names, key=common)
