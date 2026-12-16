"""Crew tests with a scripted model and the real bench (needs .work/cantools, see README). No API key.
Run: python -m unittest discover tests -v"""
import json
import unittest
from pathlib import Path

from crew import agents
from crew.bench import Bench
from crew.graph import MAX_ATTEMPTS, run_case

ROOT = Path(__file__).resolve().parent.parent
CASES = {c["id"]: c for c in json.loads((ROOT / "golden" / "cases.json").read_text())["cases"]}
RG10 = CASES["RG10"]  # logreader crashes on candump ERRORFRAME lines

GOOD = '''import cantools

def test_errorframe_line_is_skipped():
    parser = cantools.logreader.Parser()
    assert parser.parse("  vcan0  20000004   [8]  00 00 00 00 00 00 00 00   ERRORFRAME") is None
'''
PASSES_BEFORE_FIX = '''import cantools

def test_normal_line_parses():
    parser = cantools.logreader.Parser()
    assert parser.parse("  vcan0  0C8   [8]  F0 00 00 00 00 00 00 00").frame_id == 0xC8
'''
IMPORT_ERROR = '''from cantools.logreader import ThisDoesNotExist

def test_x():
    assert ThisDoesNotExist
'''


def scripted(tests, review_verdict="approve"):
    it = iter(tests)
    calls = []

    def llm(schema, system, user):
        calls.append((schema.__name__, user))
        if schema is agents.Triage:
            return schema(component="logreader", bug_type="crash", symptom="crash on ERRORFRAME", minimal_trigger="ERRORFRAME line")
        if schema is agents.RootCause:
            return schema(faulty_function="unpack", file="src/cantools/logreader.py", root_cause="regex did not allow ERRORFRAME",
                          trigger_condition="line ends with ERRORFRAME", observable_assertion="parse() returns None")
        if schema is agents.TestFile:
            return schema(filename="tests/test_regression_rg10.py", code=next(it), rationale="scripted")
        return schema(verdict=review_verdict, asserts_the_symptom=True, minimal=True, feedback="tighten the assertion")

    llm.calls = calls
    return llm


class BenchTests(unittest.TestCase):
    bench = Bench()

    @classmethod
    def tearDownClass(cls):
        cls.bench.checkout("master")

    def _f2p(self, code):
        return self.bench.fail_to_pass(RG10["before_sha"], RG10["fix_sha"], {"tests/test_tmp_rg10.py": code}, ["tests/test_tmp_rg10.py"])

    def test_good_test_is_fail_to_pass(self):
        r = self._f2p(GOOD)
        self.assertEqual((r.before.outcome, r.after.outcome, r.valid), ("failed", "passed", True))

    def test_test_that_passes_before_fix_is_rejected(self):
        r = self._f2p(PASSES_BEFORE_FIX)
        self.assertEqual((r.before.outcome, r.valid), ("passed", False))

    def test_import_error_is_not_counted_as_a_failure(self):
        r = self._f2p(IMPORT_ERROR)
        self.assertEqual((r.before.outcome, r.valid), ("error", False))

    def test_conventions_fall_back_when_the_fix_adds_the_test_module(self):
        # RG case whose fix commit creates tests/test_dbc_display_text.py: it does not exist before the fix
        sha, new_module = "3fcf1d1f013faffad13ff9b2425388df96dd734a", "tests/test_dbc_display_text.py"
        self.assertFalse(self.bench.exists(sha, new_module))
        conv = self.bench.conventions_file(sha, new_module)
        self.assertTrue(conv.startswith("tests/test_") and self.bench.exists(sha, conv))
        self.assertEqual(self.bench.conventions_file(sha, conv), conv)


class GraphTests(unittest.TestCase):
    bench = Bench()

    @classmethod
    def tearDownClass(cls):
        cls.bench.checkout("master")

    def test_happy_path_reaches_human_gate(self):
        seen = {}
        out = run_case(RG10, scripted([GOOD]), self.bench, decide=lambda p: seen.update(p) or "approve")
        self.assertEqual((out["status"], out["attempts"]), ("approved", 1))
        self.assertEqual(seen["test_file"], "tests/test_regression_rg10.py")
        self.assertIn("failed", seen["bench"])
        self.assertEqual([e["node"] for e in out["events"]],
                         ["gather_context", "triage", "root_cause", "author", "bench", "review", "human_gate"])

    def test_bench_overrides_an_approving_reviewer_then_author_retries(self):
        llm = scripted([PASSES_BEFORE_FIX, GOOD], review_verdict="approve")
        out = run_case(RG10, llm, self.bench)
        reviews = [e["verdict"] for e in out["events"] if e["node"] == "review"]
        self.assertEqual(reviews, ["revise", "approve"])
        self.assertEqual((out["status"], out["attempts"]), ("approved", 2))
        retry_prompt = [u for name, u in llm.calls if name == "TestFile"][1]
        self.assertIn("Bench result", retry_prompt)        # author sees the bench verdict
        self.assertIn("Overridden", retry_prompt)          # and why its test was rejected

    def test_every_agent_call_carries_langfuse_session_trace_and_attempt(self):
        base = scripted([PASSES_BEFORE_FIX, GOOD], review_verdict="approve")
        sent = []

        def llm(schema, system, user):
            sent.append(agents.trace_fields(schema.__name__))   # what openrouter_llm would add to the request
            return base(schema, system, user)
        self.assertEqual(agents.trace_fields("Triage"), {})       # no session outside an eval run: nothing sent
        with agents.trace_context(session_id="s1", trace_id="s1-RG10", trace_name="bug-to-test-agents crew RG10"):
            run_case(RG10, llm, self.bench)
        self.assertTrue(all(t["session_id"] == "s1" and t["trace"]["trace_id"] == "s1-RG10" for t in sent))
        self.assertEqual([t["trace"]["generation_name"] for t in sent],
                         ["Triage", "RootCause", "TestFile (attempt 1)", "Review (attempt 1)",
                          "TestFile (attempt 2)", "Review (attempt 2)"])

    def test_gives_up_after_max_attempts(self):
        out = run_case(RG10, scripted([PASSES_BEFORE_FIX] * MAX_ATTEMPTS), self.bench)
        self.assertEqual((out["status"], out["attempts"]), ("gave_up", MAX_ATTEMPTS))

    def test_human_can_reject(self):
        out = run_case(RG10, scripted([GOOD]), self.bench, decide=lambda p: "no")
        self.assertEqual(out["status"], "rejected")

    def test_root_cause_agent_sees_the_fix_diff_but_author_never_sees_oracle_test(self):
        llm = scripted([GOOD])
        run_case(RG10, llm, self.bench)
        rc_prompt = next(u for name, u in llm.calls if name == "RootCause")
        author_prompt = next(u for name, u in llm.calls if name == "TestFile")
        self.assertIn("error_frame", rc_prompt)
        before = self.bench.show(RG10["before_sha"], RG10["test_module"]).decode()
        new_in_fix = [n for n in RG10["oracle_tests"] if f"def {n}(" not in before]
        self.assertTrue(new_in_fix)
        for oracle_name in new_in_fix:               # tests the maintainers added with the fix
            self.assertNotIn(oracle_name, author_prompt)


if __name__ == "__main__":
    unittest.main()
