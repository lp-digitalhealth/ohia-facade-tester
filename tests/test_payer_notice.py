import unittest

from tester.checks.payer_notice import build_referral, referral_id
from tester.config import Config
from tester.runner import load_case, run_cases
from tests.fake_payer import FakePayer
from tests.fake_server import TOKEN

STEPS = {f"N{n:02d}" for n in range(1, 8)}


def run(**modes: bool) -> dict:
    with FakePayer(**modes) as server:
        return run_cases(["payer-notice"], Config(base_url=server.base_url, api_token=TOKEN, allow_http=True))


def failed(report: dict) -> set[str]:
    return {s["id"] for c in report["cases"] for s in c["steps"] if not s["passed"]}


class NoticeAgainstAHealthyServer(unittest.TestCase):
    def test_every_step_passes(self):
        report = run()
        self.assertEqual(failed(report), set(), [s for c in report["cases"] for s in c["steps"] if not s["passed"]])
        self.assertEqual(report["summary"]["steps"], 7)

    def test_the_case_has_the_seven_steps(self):
        self.assertEqual({s["id"] for s in load_case("payer-notice")["steps"]}, STEPS)

    def test_the_token_never_appears_in_the_report(self):
        self.assertNotIn(TOKEN, str(run()))

    def test_two_runs_never_reuse_an_id(self):
        a, b = build_referral("aaa"), build_referral("bbb")
        ids = lambda bundle: {e["resource"]["id"] for e in bundle["entry"]}  # noqa: E731
        self.assertEqual(ids(a) & ids(b), set())
        self.assertNotEqual(referral_id("aaa"), referral_id("bbb"))


class EachStepFailsWhenItsRuleIsBroken(unittest.TestCase):
    """Controls: each broken server fails the steps that guard the broken rule, and the others still pass."""

    def test_no_receipt_id_stops_everything_that_needs_it(self):
        self.assertEqual(failed(run(no_receipt_header=True)), {"N01", "N02", "N03", "N04", "N06", "N07"})

    def test_a_server_that_does_not_list_the_notice(self):
        self.assertEqual(failed(run(drop_notices=True)), {"N02", "N04"})

    def test_a_filter_that_matches_any_referral_id(self):
        self.assertEqual(failed(run(ignore_filter=True)), {"N03"})

    def test_a_list_that_is_oldest_first(self):
        # N05 has sent a second referral only after N04, so seed one first to make the order visible
        with FakePayer(oldest_first=True) as server:
            cfg = Config(base_url=server.base_url, api_token=TOKEN, allow_http=True)
            run_cases(["payer-notice"], cfg)
            self.assertEqual(failed(run_cases(["payer-notice"], cfg)), {"N04"})

    def test_a_note_to_a_clinician_shown_to_the_plan(self):
        self.assertEqual(failed(run(any_recipient=True)), {"N05"})

    def test_a_stored_referral_that_was_rewritten(self):
        self.assertEqual(failed(run(reformat=True)), {"N06"})

    def test_a_server_that_answers_without_the_token(self):
        self.assertEqual(failed(run(open=True)), {"N07"})


if __name__ == "__main__":
    unittest.main()
