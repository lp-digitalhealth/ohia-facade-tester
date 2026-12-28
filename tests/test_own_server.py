"""Loading into a team's own FHIR server, against a small model of one."""

import json
import tempfile
import unittest
from pathlib import Path

from tester import testdata
from tester.exchange import Exchange
from tester.own_server import Refused, load_into

SERVER = "http://localhost:8080/fhir"


def entry(address: str, **fields) -> dict:
    kind, id_ = address.split("/")
    return {"resource": {"resourceType": kind, "id": id_, **fields}, "request": {"method": "PUT", "url": address}}


class Server:
    """Stores what it takes. `refuses`: records it does not take. `loses`: records it says it took."""

    def __init__(self, refuses=(), loses=(), down=False):
        self.records, self.refuses, self.loses, self.down, self.calls = {}, set(refuses), set(loses), down, []

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        self.calls.append((method, url, bearer))
        if self.down:
            return Exchange(method, url, {}, "", -1, error="ConnectionRefusedError")
        if method == "GET":
            r = self.records.get(url.removeprefix(SERVER + "/"))
            return Exchange(method, url, {}, "", 200 if r else 404, response_body=json.dumps(r or {}).encode())
        bundle = json.loads(body)
        outcome = {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "this server does not take it"}]}
        if bundle["type"] == "transaction" and any(e["request"]["url"] in self.refuses for e in bundle["entry"]):
            return Exchange(method, url, {}, "", 422, response_body=json.dumps(outcome).encode())
        answers = []
        for e in bundle["entry"]:
            address = e["request"]["url"]
            if address in self.refuses:
                answers.append({"response": {"status": "422 Unprocessable", "outcome": outcome}})
                continue
            answers.append({"response": {"status": "200 OK" if address in self.records else "201 Created"}})
            if address not in self.loses:
                self.records[address] = e["resource"]
        return Exchange(method, url, {}, "", 200, response_body=json.dumps({"entry": answers}).encode())


class LoadInto(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name)
        self.publish("uc01", {1: [entry("Patient/p", name="one"), entry("Task/t", status="requested")],
                              2: [entry("Patient/p", name="one"), entry("Task/t", status="completed"), entry("Observation/o")]})
        self.publish("uc02", {1: [entry("Patient/p", name="two")]})
        self.said = []

    def publish(self, use_case, interactions):
        for number, entries in interactions.items():
            folder = self.folder / use_case / "fhir" / "interactions" / f"interaction-{number:02d}"
            folder.mkdir(parents=True)
            (folder / f"interaction-{number:02d}-bundle.json").write_text(json.dumps({"entry": entries}))
        (self.folder / use_case / "version.json").write_text(json.dumps({"commit": "a" * 40}))

    def load(self, server, use_cases=("uc01",), up_to=None, answer="yes", **more):
        self.said.clear()

        def ask(question):
            self.said.append(question)
            self.assertFalse(server.calls, "it must ask before it sends anything")
            return answer
        if server.calls:
            server.calls.clear()
        return load_into(SERVER, list(use_cases), up_to, ask=ask, say=self.said.append, http=server, folder=self.folder, **more)

    def text(self):
        return "\n".join(self.said)

    def test_every_record_is_there_and_a_second_run_adds_none(self):
        server = Server()
        self.assertTrue(self.load(server))
        self.assertEqual({"Patient/p", "Task/t", "Observation/o"}, set(server.records))
        self.assertEqual("completed", server.records["Task/t"]["status"])
        self.assertIn("3 were new, 0 were there before", self.text())
        server.records["Task/t"]["status"] = "changed by a test"
        self.assertTrue(self.load(server))
        self.assertIn("0 were new, 3 were there before", self.text())
        self.assertEqual("completed", server.records["Task/t"]["status"], "the published record is put back")

    def test_up_to_an_interaction(self):
        server = Server()
        self.assertTrue(self.load(server, up_to=1))
        self.assertEqual("requested", server.records["Task/t"]["status"])
        self.assertNotIn("Observation/o", server.records)
        with self.assertRaisesRegex(Refused, "no records for interaction 9"):
            self.load(server, up_to=9)

    def test_without_a_yes_nothing_is_sent(self):
        for answer in ("", "y", "no", "yes please"):
            server = Server()
            self.assertFalse(self.load(server, answer=answer))
            self.assertEqual([], server.calls)
            self.assertIn("Nothing was written", self.text())

    def test_it_shows_the_address_the_use_cases_and_the_version_first(self):
        self.load(Server(), ("uc01", "uc02"), answer="no")
        before = self.text().split("Write these records?")[0]
        for part in (SERVER, "uc01, interactions up to 2: 3 records", "uc02, interactions up to 1: 1 records", "aaaaaaa", "1 records have the same id"):
            self.assertIn(part, before)

    def test_a_refused_record_is_named_and_the_others_are_stored(self):
        server = Server(refuses={"Observation/o"})
        self.assertFalse(self.load(server))
        self.assertIn("REFUSED Observation/o: this server does not take it", self.text())
        self.assertIn("FAIL uc01: 2 of 3", self.text())
        self.assertEqual({"Patient/p", "Task/t"}, set(server.records))

    def test_a_record_that_the_server_only_says_it_took_is_named(self):
        self.assertFalse(self.load(Server(loses={"Task/t"})))
        self.assertIn("MISSING Task/t", self.text())

    def test_a_server_that_does_not_answer(self):
        self.assertFalse(self.load(Server(down=True)))
        self.assertIn("did not answer", self.text())

    def test_the_token_is_sent_and_not_shown(self):
        server = Server()
        self.load(server, token="very-secret")
        self.assertEqual({"very-secret"}, {call[2] for call in server.calls})
        self.assertNotIn("very-secret", self.text())

    def test_addresses(self):
        for address in ("http://server.example.org/fhir", "localhost:8080/fhir", "https://user:pw@server.example.org", "ftp://localhost"):
            with self.assertRaises(Refused):
                load_into(address, ["uc01"], None, ask=self.fail, say=self.fail, http=Server(), folder=self.folder)

    def test_a_use_case_that_is_not_loaded(self):
        with self.assertRaisesRegex(testdata.DataError, "python -m tester load uc08"):
            self.load(Server(), ("uc08",))


if __name__ == "__main__":
    unittest.main()
