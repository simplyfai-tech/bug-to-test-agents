"""Run the crew on golden cases or on your own bug.

  python -m crew.run --case RG06                       # asks you at the human gate
  python -m crew.run --case RG06 --approve auto        # evals
  python -m crew.run --case RG06 --approve pr          # GitHub Actions: write a PR bundle, a human approves by merging
  python -m crew.run --bug "decode() fails when ..." --fix <sha>   # any cantools fix commit

Needs OPENROUTER_API_KEY. Output: out/<case>/ with the test, bench evidence, and the full event log.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from crew.agents import openrouter_llm
from crew.bench import Bench
from crew.graph import run_case

ROOT = Path(__file__).resolve().parent.parent
CASES = {c["id"]: c for c in json.loads((ROOT / "golden" / "cases.json").read_text())["cases"]}


def ask(payload: dict) -> str:
    print(f"\n=== Human gate: {payload['case']} ===\n{payload['test_code']}\nBench: {payload['bench']}\n"
          f"Root cause: {payload['root_cause']}")
    return input("Approve this regression test? [y/N] ")


def write_bundle(out: dict, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    t, b = out.get("test", {}), out.get("bench", {})
    if t:
        (folder / Path(t["filename"]).name).write_text(t["code"])
    (folder / "events.json").write_text(json.dumps(out.get("events", []), indent=2))
    (folder / "EVIDENCE.md").write_text("\n".join([
        f"# Regression test for {out['case']['id']}: {out.get('status')}", "",
        f"**Bug report:** {out['case']['bug_report']}", "",
        f"**Root cause (agent):** {out.get('root_cause', {}).get('root_cause', '-')}", "",
        f"**Bench:** {b.get('summary', '-')}  ", f"**Fail-to-pass valid:** {b.get('valid')}  ",
        f"**Attempts:** {out.get('attempts')}", "",
        f"Before fix `{out['case']['before_sha'][:10]}` / after fix `{out['case']['fix_sha'][:10]}`."]) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--case")
    ap.add_argument("--bug", help="bug report text (with --fix)")
    ap.add_argument("--fix", help="cantools fix commit sha (with --bug)")
    ap.add_argument("--test-module", default="", help="existing test module to learn conventions from")
    ap.add_argument("--approve", choices=["ask", "auto", "pr"], default="ask")
    a = ap.parse_args()
    bench = Bench()
    if a.case:
        case = CASES[a.case]
    else:
        fix = bench.git("rev-parse", a.fix).strip()
        case = {"id": f"BUG-{fix[:8]}", "bug_report": a.bug, "fix_sha": fix, "before_sha": bench.git("rev-parse", f"{fix}^").strip(),
                "test_module": a.test_module, "attachments": []}
    decide = {"ask": ask, "auto": lambda p: "approve", "pr": lambda p: "approve"}[a.approve]
    head = bench.git("rev-parse", "HEAD").strip()
    try:
        out = run_case(case, openrouter_llm(), bench, decide)
    finally:
        bench.checkout(head)
    write_bundle(out, ROOT / "out" / case["id"])
    print(f"{case['id']}: {out['status']} after {out['attempts']} attempt(s). {out.get('bench', {}).get('summary', '')}")
