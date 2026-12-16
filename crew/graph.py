"""The crew as a LangGraph state machine.

  gather_context -> triage -> root_cause -> author -> bench -> review --approve--> human_gate -> END
                                              ^                   |
                                              +------revise-------+   (max MAX_ATTEMPTS, then give_up)

The bench (deterministic fail-to-pass run) sits between author and reviewer, so the reviewer judges real pytest
output, and a test the bench rejects can never be approved. The human gate is a LangGraph interrupt: the run
pauses with a PR-ready bundle and resumes with approve / reject.
"""
from __future__ import annotations

import json
import operator
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from crew import agents
from crew.bench import Bench

MAX_ATTEMPTS = 3


class CrewState(TypedDict, total=False):
    case: dict
    context: dict
    triage: dict
    root_cause: dict
    test: dict
    bench: dict
    review: dict
    attempts: int
    events: Annotated[list, operator.add]
    status: str  # approved | rejected | gave_up


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"\n... [{len(text) - n} chars clipped]"


def build(llm: agents.LLM, bench: Bench, checkpointer=None):
    def gather_context(s: CrewState):
        c = s["case"]
        fix_diff = bench.git("show", "--format=", c["fix_sha"], "--", "src")
        conv = bench.conventions_file(c["before_sha"], c["test_module"]) if c.get("test_module") else None
        test_head = bench.show(c["before_sha"], conv).decode()[:3000] if conv else ""
        attachments = {p: _clip(bench.show(c["fix_sha"], p).decode("utf-8", "replace"), 1500) for p in c.get("attachments", [])}
        return {"context": {"fix_diff": _clip(fix_diff, 12000), "test_conventions": test_head, "attachments": attachments},
                "attempts": 0, "events": [{"node": "gather_context", "diff_chars": len(fix_diff)}]}

    def triage(s: CrewState):
        t = llm(agents.Triage, agents.TRIAGE_SYS, f"Bug report:\n{s['case']['bug_report']}")
        return {"triage": t.model_dump(), "events": [{"node": "triage", **t.model_dump()}]}

    def root_cause(s: CrewState):
        r = llm(agents.RootCause, agents.ROOT_CAUSE_SYS,
                f"Bug report:\n{s['case']['bug_report']}\n\nTriage:\n{json.dumps(s['triage'])}\n\nFix diff:\n{s['context']['fix_diff']}")
        return {"root_cause": r.model_dump(), "events": [{"node": "root_cause", "faulty_function": r.faulty_function}]}

    def author(s: CrewState):
        c, ctx = s["case"], s["context"]
        prompt = [f"Case {c['id']}. Bug report:\n{c['bug_report']}",
                  f"Triage:\n{json.dumps(s['triage'])}", f"Root cause:\n{json.dumps(s['root_cause'])}",
                  f"Test conventions (existing test file before the fix; write your test as {c.get('test_module')}):\n{ctx['test_conventions']}"]
        if ctx["attachments"]:
            prompt.append("Attached data files:\n" + "\n".join(f"--- {p}\n{v}" for p, v in ctx["attachments"].items()))
        if s.get("review") and s["review"].get("verdict") == "revise":
            prompt.append(f"Your previous test:\n{s['test']['code']}\n\nBench result: {s['bench']['summary']}\n"
                          f"Pytest output (before fix):\n{s['bench']['before_tail']}\n\nReviewer feedback:\n{s['review']['feedback']}")
        with agents.trace_context(attempt=s.get("attempts", 0) + 1):
            t = llm(agents.TestFile, agents.AUTHOR_SYS, "\n\n".join(prompt))
        name = t.filename if t.filename.startswith("tests/test_") and t.filename.endswith(".py") \
            else f"tests/test_regression_{c['id'].lower()}.py"
        return {"test": {"filename": name, "code": t.code, "rationale": t.rationale},
                "attempts": s.get("attempts", 0) + 1,
                "events": [{"node": "author", "attempt": s.get("attempts", 0) + 1, "lines": t.code.count(chr(10)) + 1}]}

    def run_bench(s: CrewState):
        c, t = s["case"], s["test"]
        files: dict[str, Any] = {p: bench.show(c["fix_sha"], p) for p in c.get("attachments", [])}
        files[t["filename"]] = t["code"]
        r = bench.fail_to_pass(c["before_sha"], c["fix_sha"], files, [t["filename"]])
        out = {"valid": r.valid, "before": r.before.outcome, "after": r.after.outcome, "summary": r.summary(),
               "before_tail": _clip(r.before.tail, 2500), "after_tail": _clip(r.after.tail, 1500)}
        return {"bench": out, "events": [{"node": "bench", "attempt": s["attempts"], "valid": r.valid,
                                          "before": r.before.outcome, "after": r.after.outcome}]}

    def review(s: CrewState):
        b = s["bench"]
        with agents.trace_context(attempt=s.get("attempts")):
            r = llm(agents.Review, agents.REVIEW_SYS,
                f"Bug report:\n{s['case']['bug_report']}\n\nTest ({s['test']['filename']}):\n{s['test']['code']}\n\n"
                f"Bench: {b['summary']}\nBefore-fix output:\n{b['before_tail']}\nAfter-fix output:\n{b['after_tail']}")
        verdict = r.model_dump()
        if not b["valid"] and verdict["verdict"] == "approve":  # policy: the bench outranks the reviewer
            verdict = {**verdict, "verdict": "revise",
                       "feedback": f"Overridden: the bench rejected this test ({b['summary']}). " + verdict["feedback"]}
        return {"review": verdict, "events": [{"node": "review", "verdict": verdict["verdict"]}]}

    def route_after_review(s: CrewState) -> str:
        if s["review"]["verdict"] == "approve":
            return "human_gate"
        return "author" if s["attempts"] < MAX_ATTEMPTS else "give_up"

    def human_gate(s: CrewState):
        decision = interrupt({
            "case": s["case"]["id"], "test_file": s["test"]["filename"], "test_code": s["test"]["code"],
            "bench": s["bench"]["summary"], "root_cause": s["root_cause"]["root_cause"],
            "question": "Merge this regression test?"})
        approved = decision is True or str(decision).lower() in ("approve", "approved", "yes", "y")
        return {"status": "approved" if approved else "rejected",
                "events": [{"node": "human_gate", "decision": "approve" if approved else "reject"}]}

    def give_up(s: CrewState):
        return {"status": "gave_up", "events": [{"node": "give_up", "attempts": s["attempts"]}]}

    g = StateGraph(CrewState)
    for name, fn in [("gather_context", gather_context), ("triage", triage), ("root_cause", root_cause),
                     ("author", author), ("bench", run_bench), ("review", review), ("human_gate", human_gate),
                     ("give_up", give_up)]:
        g.add_node(name, fn)
    g.add_edge(START, "gather_context")
    g.add_edge("gather_context", "triage")
    g.add_edge("triage", "root_cause")
    g.add_edge("root_cause", "author")
    g.add_edge("author", "bench")
    g.add_edge("bench", "review")
    g.add_conditional_edges("review", route_after_review, ["human_gate", "author", "give_up"])
    g.add_edge("human_gate", END)
    g.add_edge("give_up", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


def run_case(case: dict, llm: agents.LLM, bench: Bench, decide=lambda payload: "approve") -> dict:
    """Run one case end to end. `decide` answers the human gate (CLI prompt, PR review, or auto in evals)."""
    graph = build(llm, bench)
    cfg = {"configurable": {"thread_id": case["id"]}}
    res = graph.invoke({"case": case}, cfg, version="v2")
    while res.interrupts:
        res = graph.invoke(Command(resume=decide(res.interrupts[0].value)), cfg, version="v2")
    return res.value
