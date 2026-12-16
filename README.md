# Regression Crew

**A multi-agent LangGraph crew that turns a fixed bug into a regression test, and a deterministic bench that proves the test is real: it must fail on the code before the fix and pass on the code after. Scored on 12 real bugs from [cantools](https://github.com/cantools/cantools), the open-source Python library for CAN bus databases.**

LangGraph · Claude via OpenRouter · Pydantic structured output · pytest · GitHub Actions

![tests](https://github.com/simplyfai-tech/regression-crew/actions/workflows/test.yml/badge.svg)

---

## Why

Every fixed defect should leave a test behind, so it stays fixed release after release. Writing those tests is the job everyone postpones. LLMs can write them, but an LLM-written test that passes proves nothing on its own. Plenty of tests pass on the buggy code too.

So the crew never judges its own output. A test is accepted only when the **bench** checks out the target repository twice and sees it **fail before the fix and pass after**: the fail-to-pass standard SWE-bench uses. The LLMs reason; the bench decides.

## The crew

```mermaid
flowchart TB
  S(["Fixed bug: report + fix commit"]) --> G["gather_context · deterministic<br/>fix diff, test conventions, attachments"]
  G --> T["Triage agent<br/>component, bug type, minimal trigger"]
  T --> R["Root-cause agent<br/>reads the fix diff: faulty function,<br/>trigger, what a test must assert"]
  R --> A["Test-author agent<br/>writes a pytest module"]
  A --> B["Bench · deterministic<br/>pytest on BEFORE and AFTER commits"]
  B --> V["Reviewer agent<br/>reads the test + real pytest output"]
  V -->|"revise: feedback + bench output<br/>(max 3 attempts)"| A
  V -->|"approve, and bench says fail→pass"| H{{"Human gate · LangGraph interrupt<br/>CLI prompt, or draft PR review"}}
  V -->|attempts exhausted| X(["give_up"])
  H -->|approve| OK(["approved test + evidence"])
  H -->|reject| NO(["rejected"])
```

This is the compiled LangGraph (`crew.graph.build(...).get_graph()`), annotated. Design choices:

- **Typed handoffs.** Each agent returns a Pydantic model (`Triage`, `RootCause`, `TestFile`, `Review`) through `with_structured_output`. No agent parses another agent's prose.
- **Least context.** The root-cause agent sees the fix diff. The test author sees the root cause, the test file's conventions as they were *before* the fix, and attached data files. It never sees the maintainers' test (a unit test checks this).
- **The bench outranks the reviewer.** If the reviewer approves a test the bench rejected, the graph overrides it to `revise` and tells the author why, with the pytest output. An LLM cannot approve its way past a failing check.
- **Bounded.** At most 3 author attempts, then `give_up` with the evidence. No silent loops.
- **Human in the loop.** `interrupt()` pauses the graph at a checkpoint with a PR-ready bundle. In GitHub Actions, the bundle becomes a **draft pull request**: merging approves the test, closing rejects it.

## Golden set: 12 real cantools bugs

[`golden/cases.json`](golden/cases.json): real fix commits from 2026, across every part of the library. Each bug report was rewritten to describe only the user-visible symptom, the way a user would file it.

| ID | Area | Symptom |
|---|---|---|
| RG01 | DBC | Quote in a unit or choice text → dumped file can't be reloaded |
| RG02 | DBC | Quoted STRING attribute value lost on dump → reload |
| RG03 | SYM | Quote in unit or enum choice garbled on round trip |
| RG04 | SYM | Multiplexed message with a longer later `Len` fails to load |
| RG05 | SYM | Multiplexer id 10–15 written so the file can't be reloaded |
| RG06 | Decoding | `decode()` fails for a scaled multiplexer, works with `scaling=False` |
| RG07 | Decoding | Little-endian container headers decode wrong contained ids |
| RG08 | C codegen | Negative factor → impossible `is_in_range()` check in generated C |
| RG09 | Log reader | Relative `candump -tz -l` timestamps read as 1970 dates |
| RG10 | Log reader | Crash on candump `ERRORFRAME` lines |
| RG11 | ARXML | Limits written as `0.0` → `TypeError` when encoding by choice name |
| RG12 | KCD | Auto message length too short when the last-ending signal isn't the last-starting one |

## Results (fail-to-pass on the bench)

| Runner | Fail→pass | Notes |
|---|---|---|
| **Oracle**: tests the maintainers shipped with each fix | **12/12** | Proves the bench reproduces every bug. Runs in CI (about 25 s). |
| Single agent: one LLM call, bug report + diff → test | *pending first run* | Same model, no triage, root cause, review or retries |
| **Crew** (Claude Sonnet 4.6) | *pending first run* | Also reports first-try rate and mean attempts |

The single-agent row is there to answer the question that matters: **does the multi-agent structure earn its cost?** The LLM rows are filled from real runs only (`python -m evals.run_eval --single --crew`), never estimated.

## Run it

```bash
git clone --filter=blob:none https://github.com/cantools/cantools .work/cantools
python -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pip install -e .work/cantools
.venv/bin/python -m unittest discover tests -v        # graph + bench, scripted model, no key
.venv/bin/python -m evals.run_eval --oracle --gate    # bench reproduces all 12 bugs

export OPENROUTER_API_KEY=...                          # one key for every agent
.venv/bin/python -m crew.run --case RG06               # pauses at the human gate
.venv/bin/python -m crew.run --fix <cantools sha> --bug "what the user saw"   # any cantools fix
.venv/bin/python -m evals.run_eval --single --crew     # fill in the results table
```

**In GitHub Actions** ([`crew.yml`](.github/workflows/crew.yml)): label an issue `needs-regression-test` with a line `fix: <sha>` in its body, or run the workflow by hand. The crew runs and opens a draft PR containing the test, `EVIDENCE.md` (root cause, bench result, attempts) and the full event log. Issue text reaches the scripts only through environment variables, and only people with triage access can add the label, so strangers can't spend the API budget.

## Tests

`tests/test_crew.py` runs the real graph and the real bench with a scripted model:
- happy path reaches the human gate with the bench evidence
- a test that **passes before the fix** is rejected by the bench, the reviewer's approval is overridden, and the author's retry prompt contains the bench output
- the crew gives up after 3 bad attempts
- the human can reject
- an import error before the fix is not counted as a valid failure
- the author never sees the test functions the maintainers added with the fix

## Repo map

```
crew/bench.py        fail-to-pass validator (git checkout + pytest, outcome classification)
crew/agents.py       4 agents: Pydantic schemas + prompts + OpenRouter client
crew/graph.py        LangGraph state machine, review loop, interrupt-based human gate
crew/run.py          CLI and PR bundle writer
golden/              12 cases + the miner that proved each with the maintainers' test
evals/run_eval.py    oracle / single-agent / crew runners on the bench
.github/workflows/   tests + oracle gate on push; crew → draft PR on label or dispatch
```

## What I'd do next

- Run each case 3× per model and report variance alongside the pass rate
- Mutation check: a valid test should also fail on a *second* plausible buggy variant, not just this exact diff
- A cost/latency column per runner, so the single-agent vs crew trade-off is in dollars too
- Point it at a second repository to check nothing is tuned to cantools

## Author

**Sasidhar Hari:** test and validation engineering leader moving agentic AI from proof of concept to production. At Scout Motors I built the pipeline that turned resolved defects into golden regression sets for system HIL, with an engineer review step; this is that idea rebuilt in the open with agents. US patent for ML-based CAN decoding. [LinkedIn](https://www.linkedin.com/in/sasidharhari)

MIT licensed. cantools is MIT licensed and is cloned at run time, not vendored.
