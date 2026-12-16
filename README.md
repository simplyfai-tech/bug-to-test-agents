# Bug-to-Test Agents

**AI agents that turn every fixed bug into a test, so the bug can't come back. A strict checker proves each test is real.**

LangGraph · Claude via OpenRouter · Pydantic structured output · Langfuse · pytest · GitHub Actions

![tests](https://github.com/simplyfai-tech/bug-to-test-agents/actions/workflows/test.yml/badge.svg)

---

## In plain English

When a bug gets fixed, you want a test that would have caught it, so the bug can never quietly come back. Writing those tests is tedious, so teams skip it. Here a small team of AI agents writes them, and a strict checker decides whether each test is real.

**Think of it like** testing a smoke detector by lighting a match. A test is only useful if it goes off on the old, buggy code and stays quiet on the fixed code. A test that passes on both is a detector with no battery.

**What happens when you run it**
1. It reads a bug report and the code change that fixed it.
2. Four agents split the work: one sorts the bug, one finds the root cause, one writes the test, one reviews it.
3. The checker runs the test on the code before and after the fix. If the test is not real, the writer sees the actual error output and tries again, up to 3 times.
4. A person approves the final test (in GitHub, as a draft pull request).

**What we measured:** on 12 real bugs from cantools (an open-source library for CAN bus, the network inside cars), the agent team produced proven tests for 7, against 3 for a single AI call. The extra wins came from retrying with the checker's feedback, not from having more agents.

**Words we use**
- **Regression test:** a test that makes sure an old bug stays fixed.
- **Fail-to-pass:** fails on the code before the fix, passes after it. The only kind of test that counts here.

**For engineers:** A multi-agent LangGraph crew that turns a fixed bug into a regression test, and a deterministic bench that proves the test is real: it must fail on the code before the fix and pass on the code after. Scored on 12 real bugs from [cantools](https://github.com/cantools/cantools), the open-source Python library for CAN bus databases.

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
- **Observable.** Every agent call carries an OpenRouter `session_id` and `trace`: one session per eval run, one trace per bug, generations named by role and attempt (`TestFile (attempt 2)`). With OpenRouter Broadcast connected to Langfuse, a whole crew run can be replayed agent by agent.
- **Human in the loop.** `interrupt()` pauses the graph at a checkpoint with a PR-ready bundle. In GitHub Actions, the bundle becomes a **draft pull request**: merging approves the test, closing rejects it.

## Golden set: 12 real cantools bugs

[`golden/cases.json`](golden/cases.json): real fix commits from 2026, across every part of the library. Each bug report was rewritten to describe only the user-visible symptom, the way a user would file it.

| ID | Area | Symptom |
|---|---|---|
| RG01 | DBC | Quote in a unit or choice text → dumped file can't be reloaded |
| RG02 | DBC | Quoted STRING attribute value lost on dump → reload |
| RG03 | SYM | Quote in unit or enum choice garbled on round trip |
| RG04 | SYM | Multiplexed message with a longer later `Len` fails to load |
| RG05 | SYM | Multiplexer id 10 to 15 written so the file can't be reloaded |
| RG06 | Decoding | `decode()` fails for a scaled multiplexer, works with `scaling=False` |
| RG07 | Decoding | Little-endian container headers decode wrong contained ids |
| RG08 | C codegen | Negative factor → impossible `is_in_range()` check in generated C |
| RG09 | Log reader | Relative `candump -tz -l` timestamps read as 1970 dates |
| RG10 | Log reader | Crash on candump `ERRORFRAME` lines |
| RG11 | ARXML | Limits written as `0.0` → `TypeError` when encoding by choice name |
| RG12 | KCD | Auto message length too short when the last-ending signal isn't the last-starting one |

## Results (fail-to-pass on the bench)

A generated test counts only if the bench proves it **fails on the code before the fix and passes after**. Same 12 bugs, same model (Claude Haiku 5.5 via OpenRouter), same bench.

| Runner | Fail→pass | First try | Mean attempts | Cost | Wall time |
|---|---|---|---|---|---|
| **Oracle**: the tests the maintainers shipped with each fix | **12/12** | | | $0 | 25 s (runs in CI) |
| Single agent: one call, bug report + fix diff → test | 3/12 | 3/12 | 1 | ≈ $0.02 | 3 min |
| **Crew**: triage → root cause → author → bench → review, up to 3 attempts | **7/12** | 3/12 | 2.3 | ≈ $0.08 | 9 min |

Per-case results: [`evals/results/`](evals/results/).

### What the eval taught me

1. **The structure earned its cost, but not where I expected.** The crew more than doubled the fail-to-pass rate (3 → 7) for about 4× the spend. Every case the single agent solved, the crew solved too; it added RG01, RG03, RG05 and RG10.
2. **The gain came from the feedback loop, not the extra agents.** On the first attempt the crew was exactly as good as the single agent: 3/12. The four extra wins all came on attempts 2 and 3, after the author saw the bench's pytest output and the reviewer's note. Triage and root-cause analysis alone did not make the first draft better; a verifier in the loop did.
3. **The bench has to outrank the reviewer.** The policy that a bench rejection overrides a reviewer approval is what forces those retries; without it the crew would have shipped tests that pass on the buggy code.
4. **One failure mode explains all five misses.** In RG04, RG07, RG08, RG11 and RG12 the final test still fails *after* the fix: the agents reproduced the bug but asserted a "correct" behaviour that even the fixed code doesn't have. The next lever is letting the author see what the fixed code actually returns, not adding more agents.

## Observability (Langfuse)

Every model call goes through OpenRouter. With [OpenRouter Broadcast](https://openrouter.ai/docs/guides/features/broadcast) connected to [Langfuse](https://langfuse.com), calls are traced with no tracing SDK in the code: each request carries `session_id`, `user` and a `trace` object, and OpenRouter forwards them. Traces hold full prompts and outputs; everything sent here is public or fictional data.

| Langfuse | Here |
|---|---|
| Session | one eval run, e.g. `regression-crew-crew-<timestamp>` |
| Trace | one bug, e.g. `bug-to-test-agents crew RG03` (metadata: case, runner) |
| Generation | each agent call, named by role and attempt: `Triage`, `RootCause`, `TestFile (attempt 2)`, `Review (attempt 2)` |

This is where the results above become inspectable: open a case that needed three attempts and read what the bench told the author, and how the next draft changed. The tags travel through LangGraph in a `contextvars` context ([`crew/agents.py`](crew/agents.py)); a unit test runs a full retry loop and checks every call is tagged. Unit tests and the scripted model send nothing.

## Run it

```bash
git clone --filter=blob:none https://github.com/cantools/cantools .work/cantools
python -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pip install -e .work/cantools
.venv/bin/python -m unittest discover tests -v        # graph + bench, scripted model, no key
.venv/bin/python -m evals.run_eval --oracle --gate    # bench reproduces all 12 bugs

export OPENROUTER_API_KEY=...                          # one key for every agent
.venv/bin/python -m crew.run --case RG06               # pauses at the human gate
.venv/bin/python -m crew.run --fix <cantools sha> --bug "what the user saw"   # any cantools fix
.venv/bin/python -m evals.run_eval --single --crew     # single agent vs crew, same bench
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

## Roadmap

- Let the author run its draft against the fixed code and see real outputs before asserting them (targets the 5 misses)
- Run each case 3× per model and report variance alongside the pass rate
- Mutation check: a valid test should also fail on a *second* plausible buggy variant, not just this exact diff
- Point it at a second repository to check nothing is tuned to cantools

## Author

**Sasidhar Hari:** test and validation engineering leader moving agentic AI from proof of concept to production. At Scout Motors I built the pipeline that turned resolved defects into golden regression sets for system HIL, with an engineer review step; this is that idea rebuilt in the open with agents. US patent for ML-based CAN decoding. [LinkedIn](https://www.linkedin.com/in/sasidharhari)

MIT licensed. cantools is MIT licensed and is cloned at run time, not vendored.

## Legal

Independent personal project, not affiliated with or endorsed by the cantools project, LangChain, OpenRouter or Anthropic. cantools (MIT) is cloned at run time and not redistributed here; the golden set references its public commits by SHA, and the bug reports are rewritten in my own words.
