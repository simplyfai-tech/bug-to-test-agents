"""Mine candidate golden cases from cantools history and keep only those the ORACLE (the human-written
regression test shipped with the fix) proves on the bench: fails before the fix, passes after.

python golden/mine_cases.py SHA [SHA ...]   -> golden/oracle_check.json

For each fix commit: parent = before, commit = after; test-side files (tests/*.py and tests/files/*) are
taken from the fix commit; the selected tests are the test functions the fix added.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from crew.bench import Bench  # noqa: E402


def oracle(bench: Bench, sha: str) -> dict:
    files = bench.git("show", "--name-status", "--format=", sha).splitlines()
    test_side = [l.split("\t")[-1] for l in files if l.split("\t")[-1].startswith("tests/") and not l.startswith("D")]
    test_py = [f for f in test_side if re.match(r"tests/test_.*\.py$", f)]
    diff = bench.git("show", "--format=", sha, "--", *test_py)
    added = re.findall(r"^\+\s+def (test_\w+)", diff, re.M)
    src_diff = bench.git("show", "--format=", sha, "--", "src")
    payload = {f: bench.show(sha, f) for f in test_side}
    res = bench.fail_to_pass(f"{sha}^", sha, payload, test_py, added)
    return {"sha": sha, "parent": bench.git("rev-parse", f"{sha}^").strip(),
            "subject": bench.git("show", "-s", "--format=%s", sha).strip(),
            "date": bench.git("show", "-s", "--format=%ad", "--date=short", sha).strip(),
            "test_files": test_py, "data_files": [f for f in test_side if f not in test_py],
            "oracle_tests": added, "src_diff_lines": src_diff.count("\n"),
            "valid": res.valid, "bench": res.summary()}


if __name__ == "__main__":
    bench = Bench()
    head = bench.git("rev-parse", "HEAD").strip()
    out = []
    for sha in sys.argv[1:]:
        try:
            r = oracle(bench, sha)
        except Exception as e:  # noqa: BLE001
            r = {"sha": sha, "valid": False, "bench": f"harness error: {e}"}
        print(("OK  " if r["valid"] else "--  ") + sha[:8], r.get("subject", ""), "|", r["bench"])
        out.append(r)
    bench.checkout(head)
    (ROOT / "golden" / "oracle_check.json").write_text(json.dumps(out, indent=2))
