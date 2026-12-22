import unittest

from tester.checks.closing_loop import build_result, ids
from tester.config import Config
from tester.runner import load_case, run_cases
from tests.fake_loop import FakeLoop
from tests.fake_server import TOKEN

STEPS = {f"L{n:02d}" for n in range(1, 10)}


def run(**modes: bool) -> dict:
    with FakeLoop(**modes) as server:
        return run_cases(["closing-loop"], Config(base_url=server.base_url, api_token=TOKEN, allow_http=True))


def failed(report: dict) -> set[str]:
    return {s["id"] for c in report["cases"] for s in c["steps"] if not s["passed"]}


class LoopAgainstAHealthyServer(unittest.TestCase):
    def test_every_step_passes(self):
        report = run()
        self.assertEqual(failed(report), set(), [s for c in report["cases"] for s in c["steps"] if not s["passed"]])
        self.assertEqual({s["id"] for s in load_case("closing-loop")["steps"]}, STEPS)

    def test_a_server_that_refuses_a_changed_referral_also_passes(self):
        self.assertEqual(failed(run(refuses_changed_referral=True)), set())

    def test_the_token_never_appears_in_the_report(self):
        self.assertNotIn(TOKEN, str(run()))

    def test_two_runs_never_reuse_an_id(self):
        self.assertEqual(set(ids("aaa").values()) & set(ids("bbb").values()), set())

    def test_no_billing_or_procedure_codes_are_sent(self):
        self.assertNotIn("http://www.ada.org/cdt", str(build_result("aaa")))


class EachStepFailsWhenItsRuleIsBroken(unittest.TestCase):
    def test_an_open_referral_judged_as_closed(self):
        self.assertEqual(failed(run(closes_everything=True)), {"L02"})

    def test_a_good_result_judged_wrongly(self):
        self.assertEqual(failed(run(no_summary_seen=True)), {"L04"})

    def test_a_server_that_completes_the_referral_itself(self):
        self.assertEqual(failed(run(completes_referral=True)), {"L05"})

    def test_a_changed_referral_that_passes_unnoticed(self):
        self.assertEqual(failed(run(ignore_referral=True)), {"L06"})

    def test_a_note_listed_as_a_result_that_passes(self):
        self.assertEqual(failed(run(ignore_notes=True)), {"L07"})

    def test_an_empty_result_list_that_passes(self):
        self.assertEqual(failed(run(ignore_outputs=True)), {"L08"})

    def test_a_server_that_answers_without_the_token(self):
        self.assertEqual(failed(run(open=True)), {"L09"})


if __name__ == "__main__":
    unittest.main()
