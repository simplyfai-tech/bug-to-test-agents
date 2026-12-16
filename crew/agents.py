"""The four LLM agents. Each one has a typed output (Pydantic), a narrow job, and only the context it needs.

All agents call the model through one function, `llm(schema, system, user) -> schema instance`, so the
graph can run on OpenRouter (production) or on a scripted model (tests).
"""
from __future__ import annotations

import contextlib
import contextvars
import os
from typing import Callable, Literal, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T", bound=BaseModel)
LLM = Callable[[type[T], str, str], T]
MODEL = os.environ.get("CREW_MODEL", "anthropic/claude-haiku-5.5")

# Observability: OpenRouter Broadcast forwards `session_id`, `user` and `trace` to Langfuse (or any connected
# tool). One eval run = one session, one case = one trace, one agent call = one generation.
TRACE: contextvars.ContextVar[dict] = contextvars.ContextVar("trace", default={})


@contextlib.contextmanager
def trace_context(**fields):
    token = TRACE.set({**TRACE.get(), **fields})
    try:
        yield
    finally:
        TRACE.reset(token)


def trace_fields(schema_name: str) -> dict:
    t = dict(TRACE.get())
    session = t.pop("session_id", None)
    if not session:
        return {}
    name = schema_name + (f" (attempt {t['attempt']})" if t.get("attempt") else "")
    return {"session_id": session, "user": "portfolio-evals",
            "trace": {"environment": "eval", "model": MODEL, **t, "generation_name": name}}


class Triage(BaseModel):
    component: str = Field(description="Library area, e.g. dbc, sym, kcd, arxml, decoding, logreader, c_source")
    bug_type: Literal["crash", "wrong_output", "roundtrip_loss", "rejects_valid_input", "invalid_generated_code"]
    symptom: str = Field(description="The user-visible failure in one sentence")
    minimal_trigger: str = Field(description="The smallest input that should reproduce it")


class RootCause(BaseModel):
    faulty_function: str
    file: str
    root_cause: str = Field(description="Why the old code produced the symptom")
    trigger_condition: str = Field(description="Exact condition under which the old code misbehaves")
    observable_assertion: str = Field(description="What a test should assert that is false before the fix and true after")


class TestFile(BaseModel):
    filename: str = Field(description="tests/test_regression_<case>.py")
    code: str = Field(description="Complete pytest module")
    rationale: str


class Review(BaseModel):
    verdict: Literal["approve", "revise"]
    asserts_the_symptom: bool = Field(description="The test checks the reported behaviour, not an implementation detail")
    minimal: bool = Field(description="No unrelated assertions or brittle details (timestamps, ordering, exact error text)")
    feedback: str = Field(description="Concrete changes for the test author; empty when approving")


def openrouter_llm() -> LLM:
    from langchain_openai import ChatOpenAI

    def call(schema, system, user):
        chat = ChatOpenAI(model=MODEL, base_url="https://openrouter.ai/api/v1", api_key=os.environ["OPENROUTER_API_KEY"],
                          temperature=0, max_retries=2, timeout=120, extra_body=trace_fields(schema.__name__) or None)
        return chat.with_structured_output(schema).invoke([("system", system), ("user", user)])

    return call


TRIAGE_SYS = """You triage bug reports for cantools, a Python library for CAN bus databases (DBC, KCD, SYM, ARXML),
log parsing and C code generation. Classify the report and state the smallest input that should reproduce it.
Be concrete: name formats, signal properties and API calls."""

ROOT_CAUSE_SYS = """You are a root-cause analyst. You get a bug report, its triage and the source diff of the commit that
fixed it. Explain precisely what the old code did wrong, under which condition, and what observable behaviour a
regression test should assert (false on the old code, true on the fixed code). Reason only from the diff given."""

AUTHOR_SYS = """You write pytest regression tests for cantools. Rules:
- One self-contained module. Import cantools and its public API (cantools.database.load_string, Message.decode,
  Database.as_dbc_string, cantools.logreader.Parser, ...). Build inputs inline as strings where possible.
- Attached data files, if any, are at the given paths relative to the repo root; open them with paths built from
  os.path.dirname(__file__).
- Assert the user-visible behaviour from the bug report, so the test FAILS on the old code and PASSES on the fix.
  Do not assert exact error messages, timestamps or anything incidental.
- Do not monkeypatch cantools or copy the fix into the test.
- 1 to 3 focused test functions. No prints."""

REVIEW_SYS = """You review a generated regression test. You see the bug report, the test, and the bench result: the test
was run on the commit BEFORE the fix and on the fix commit. A useful regression test fails before and passes after.
If the bench says otherwise, explain why from the pytest output and tell the author exactly what to change.
Approve only a test that asserts the reported symptom, minimally."""
