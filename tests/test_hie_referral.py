import unittest

from tester.checks.hie_referral import RECIPIENT, SENDER, referral_bundle, unroutable, without_referral
from tester.config import Config
from tester.runner import load_case, run_cases
from tests.fake_hie import FakeHie
from tests.fake_server import TOKEN

STEPS = {f"H{n:02d}" for n in range(1, 8)}


def run(**modes: bool) -> dict:
    with FakeHie(**modes) as server:
        return run_cases(["hie-referral"], Config(base_url=server.base_url, api_token=TOKEN, allow_http=True))


def failed(report: dict) -> set[str]:
    return {s["id"] for c in report["cases"] for s in c["steps"] if not s["passed"]}


class ReferralThroughAHealthyExchange(unittest.TestCase):
    def test_every_step_passes(self):
        report = run()
        self.assertEqual(failed(report), set(), [s for c in report["cases"] for s in c["steps"] if not s["passed"]])
        self.assertEqual(report["summary"]["steps"], 7)

    def test_the_case_has_the_seven_steps(self):
        self.assertEqual({s["id"] for s in load_case("hie-referral")["steps"]}, STEPS)

    def test_the_token_never_appears_in_the_report(self):
        self.assertNotIn(TOKEN, str(run()))

    def test_the_published_referral_names_the_two_practices(self):
        by_ref = {f"{e['resource']['resourceType']}/{e['resource']['id']}": e["resource"] for e in referral_bundle()["entry"]}
        referral = next(r for r in by_ref.values() if r["resourceType"] == "ServiceRequest")
        self.assertEqual(by_ref[referral["requester"]["reference"]]["organization"]["reference"], SENDER)
        self.assertEqual(by_ref[referral["performer"][0]["reference"]]["organization"]["reference"], RECIPIENT)

    def test_the_variants_touch_no_published_record(self):
        original = referral_bundle()
        ids = {e["request"]["url"] for e in original["entry"]}
        added = {e["request"]["url"] for e in unroutable(original, "abc")["entry"]} - ids
        self.assertEqual(added, {"Organization/harness-nowhere-abc", "PractitionerRole/harness-nowhere-role-abc"})
        self.assertFalse(any(e["resource"]["resourceType"] == "ServiceRequest" for e in without_referral(original)["entry"]))
        self.assertEqual(original, referral_bundle())


class EachStepFailsWhenItsRuleIsBroken(unittest.TestCase):
    """Controls: each broken exchange fails the steps that guard the broken rule, and the others still pass."""

    def test_no_route_id_stops_everything_that_needs_it(self):
        self.assertEqual(failed(run(no_route_header=True)), {"H01", "H02", "H03", "H07"})

    def test_an_exchange_that_keeps_no_custody_log(self):
        self.assertEqual(failed(run(no_log=True)), {"H02", "H03", "H04", "H07"})

    def test_an_exchange_that_does_not_know_the_sender(self):
        self.assertEqual(failed(run(no_sender=True)), {"H02"})

    def test_an_exchange_that_rewrites_what_it_carries(self):
        self.assertEqual(failed(run(rewrites=True)), {"H03"})

    def test_a_receipt_filed_under_the_wrong_use_case(self):
        self.assertEqual(failed(run(wrong_use_case=True)), {"H03"})

    def test_an_exchange_that_accepts_what_it_cannot_route(self):
        self.assertEqual(failed(run(routes_anything=True)), {"H04", "H05"})

    def test_an_exchange_that_forgets_what_it_refused(self):
        self.assertEqual(failed(run(forgets_refusals=True)), {"H04"})

    def test_an_exchange_open_to_anyone(self):
        self.assertEqual(failed(run(open=True)), {"H06"})

    def test_a_server_whose_own_tests_do_not_see_the_exchange(self):
        self.assertEqual(failed(run(no_hie_tests=True)), {"H07"})

    def test_a_server_whose_own_tests_fail(self):
        self.assertEqual(failed(run(server_test_fails=True)), {"H07"})


if __name__ == "__main__":
    unittest.main()
