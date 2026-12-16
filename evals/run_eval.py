"""Score regression-test generators on the golden set: a test counts only if the bench proves it
fails before the fix and passes after.

  python -m evals.run_eval --oracle            # human-written tests from the fix commits (no key): bench sanity check
  python -m evals.run_eval --crew --single     # LLM runs (OPENROUTER_API_KEY)

Runners
  oracle  the regression tests the cantools maintainers actually shipped
  single  one LLM call writes the test from bug report + fix diff; no triage, root cause, review or retries
  crew    the LangGraph crew (triage -> root cause -> author -> bench -> review loop)
"""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from crew import agents
from crew.bench import Bench
from crew.graph import run_case

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((ROOT / "golden" / "cases.json").read_text())["cases"]
RESULTS = ROOT / "evals" / "results"


def oracle(bench: Bench, c: dict) -> dict:
    files = {p: bench.show(c["fix_sha"], p) for p in [c["test_module"], *c["attachments"]]}
    r = bench.fail_to_pass(c["before_sha"], c["fix_sha"], files, [c["test_module"]], c["oracle_tests"])
    return {"id": c["id"], "valid": r.valid, "attempts": 1, "bench": r.summary()}


def single(bench: Bench, c: dict, llm) -> dict:
    diff = bench.git("show", "--format=", c["fix_sha"], "--", "src")[:12000]
    t = llm(agents.TestFile, agents.AUTHOR_SYS, f"Bug report:\n{c['bug_report']}\n\nFix diff:\n{diff}")
    name = t.filename if re.match(r"tests/test_\w+\.py$", t.filename) else f"tests/test_regression_{c['id'].lower()}.py"
    files = {p: bench.show(c["fix_sha"], p) for p in c["attachments"]}
    files[name] = t.code
    r = bench.fail_to_pass(c["before_sha"], c["fix_sha"], files, [name])
    return {"id": c["id"], "valid": r.valid, "attempts": 1, "bench": r.summary()}


def crew(bench: Bench, c: dict, llm) -> dict:
    out = run_case(c, llm, bench, decide=lambda p: "approve")
    first = next((e for e in out["events"] if e["node"] == "bench"), {})
    return {"id": c["id"], "valid": out["status"] == "approved", "first_try_valid": bool(first.get("valid")),
            "attempts": out.get("attempts"), "status": out["status"], "bench": out.get("bench", {}).get("summary")}


def report(name: str, rows: list[dict], seconds: float) -> None:
    n = len(rows)
    summary = {"runner": name, "cases": n, "fail_to_pass": sum(r["valid"] for r in rows),
               "fail_to_pass_rate": round(sum(r["valid"] for r in rows) / n, 3),
               "mean_attempts": round(sum(r.get("attempts") or 0 for r in rows) / n, 2), "seconds": round(seconds)}
    if name == "crew":
        summary["first_try_valid"] = sum(r.get("first_try_valid", False) for r in rows)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2))
    print(json.dumps(summary))
    for r in rows:
        print(f"  {r['id']} {'PASS' if r['valid'] else 'FAIL'}  {r['bench']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--oracle", action="store_true")
    ap.add_argument("--single", action="store_true")
    ap.add_argument("--crew", action="store_true")
    ap.add_argument("--cases", help="comma-separated ids (default: all)")
    ap.add_argument("--gate", action="store_true", help="fail if the oracle is not 100% (bench broken)")
    a = ap.parse_args()
    cases = [c for c in CASES if not a.cases or c["id"] in a.cases.split(",")]
    bench = Bench()
    head = bench.git("rev-parse", "HEAD").strip()
    llm = agents.openrouter_llm() if (a.single or a.crew) else None
    try:
        for name, on, fn in [("oracle", a.oracle, oracle), ("single", a.single, single), ("crew", a.crew, crew)]:
            if not on:
                continue
            t0 = time.time()
            session = f"regression-crew-{name}-{time.strftime('%Y%m%d-%H%M%S')}"
            rows = []
            for c in cases:
                with agents.trace_context(session_id=session, trace_id=f"{session}-{c['id']}",
                                          trace_name=f"bug-to-test-agents {name} {c['id']}", case=c["id"], runner=name):
                    rows.append(fn(bench, c) if name == "oracle" else fn(bench, c, llm))
            report(name, rows, time.time() - t0)
            if a.gate and name == "oracle" and not all(r["valid"] for r in rows):
                raise SystemExit("GATE FAILED: the bench does not reproduce every oracle fail-to-pass")
    finally:
        bench.checkout(head)
