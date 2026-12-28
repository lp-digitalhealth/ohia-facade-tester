"""Loading into a team's own FHIR server, against a small model of one."""

import contextlib
import http.client
import http.server
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tester import testdata
from tester.__main__ import main
from tester.exchange import Exchange, HttpClient
from tester.own_server import Refused, _points_to, load_into

SERVER = "http://localhost:8080/fhir"


def entry(address: str, **fields) -> dict:
    kind, id_ = address.split("/")
    return {"resource": {"resourceType": kind, "id": id_, **fields}, "request": {"method": "PUT", "url": address}}


class Server:
    """Stores what it takes, and refuses a record that points to one that it does not have, as HAPI does.

    `refuses`: records it does not take. `loses`: records it says it took. `answers`: fixed answers, in order.
    """

    def __init__(self, refuses=(), loses=(), down=False, answers=()):
        self.answers = list(answers)
        self.records, self.refuses, self.loses, self.down, self.calls = {}, set(refuses), set(loses), down, []

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        self.calls.append((method, url, bearer))
        if self.down:
            return Exchange(method, url, {}, "", -1, error="ConnectionRefusedError")
        if method == "POST" and self.answers and (fixed := self.answers.pop(0)):
            return Exchange(method, url, {}, "", fixed[0], response_body=fixed[1])
        if method == "GET":
            r = self.records.get(url.removeprefix(SERVER + "/"))
            return Exchange(method, url, {}, "", 200 if r else 404, response_body=json.dumps(r or {}).encode())
        bundle = json.loads(body)
        outcome = {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "this server does not take it"}]}
        together = {e["request"]["url"] for e in bundle["entry"]} if bundle["type"] == "transaction" else set()

        def bad(e):
            return e["request"]["url"] in self.refuses or _points_to(e) - set(self.records) - together
        if together and any(map(bad, bundle["entry"])):
            return Exchange(method, url, {}, "", 422, response_body=json.dumps(outcome).encode())
        answers = []
        for e in bundle["entry"]:
            address = e["request"]["url"]
            if bad(e):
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

    def test_records_in_a_circle_are_stored_although_another_is_refused(self):
        def to(address):
            return {"link": [{"reference": address}]}
        self.publish("uc05", {1: [entry("Encounter/e", **to("Organization/a")), entry("Organization/a", **to("Endpoint/b")),
                                  entry("Endpoint/b", **to("Organization/a")), entry("Subscription/s"), entry("Task/w", **to("Subscription/s"))]})
        server = Server(refuses={"Subscription/s"})
        self.assertFalse(self.load(server, ("uc05",)))
        self.assertEqual({"Encounter/e", "Organization/a", "Endpoint/b"}, set(server.records))
        refused = [line for line in self.said if "REFUSED" in line]
        self.assertEqual(2, len(refused))
        self.assertIn("Subscription/s: this server", refused[0], "the cause comes first")
        self.assertIn("Task/w", refused[1])
        self.assertIn("points to Subscription/s, also refused", refused[1])
        self.assertIn("3 were new", self.text())

    def test_a_refused_circle_says_that_its_records_go_together(self):
        self.publish("uc05", {1: [entry("Organization/a", link=[{"reference": "Endpoint/b"}]), entry("Endpoint/b", link=[{"reference": "Organization/a"}])]})
        self.assertFalse(self.load(Server(refuses={"Organization/a"}), ("uc05",)))
        self.assertIn("(sent together with Organization/a: they point to each other)", self.text())

    def test_a_circle_that_is_not_answered_with_success_is_not_stored(self):
        self.publish("uc05", {1: [entry("Organization/a", link=[{"reference": "Endpoint/b"}]), entry("Endpoint/b", link=[{"reference": "Organization/a"}])]})
        odd = json.dumps({"entry": [{"response": {"status": "422"}}] * 2}).encode()
        self.assertFalse(self.load(Server(answers=[(422, b""), None, (200, odd)]), ("uc05",)))
        self.assertIn("At least 0 of 2", self.text())

    def test_what_is_not_known_is_not_said(self):
        for status, words in ((401, "Nothing was written"), (307, "Nothing was written"), (202, "not known"), (303, "not known"),
                              (503, "not known"), (200, "not known")):
            self.assertFalse(self.load(Server(answers=[(status, b'{"entry": null}')])))
            self.assertIn(words, self.said[-1], status)

    def test_a_server_that_stops_halfway(self):
        server = Server(refuses={"Observation/o"}, answers=[None, None, (503, b"")])
        self.assertFalse(self.load(server))
        self.assertIn("REFUSED Observation/o", self.text())
        self.assertIn("At least 2 of 3 records were written", self.text())

    def test_a_changed_record_is_named(self):
        server = Server()
        send = server.request

        def request(method, url, **more):
            ex = send(method, url, **more)
            if method == "GET" and url.endswith("Task/t"):
                ex.response_body = json.dumps({"resourceType": "Task", "id": "t", "status": "draft", "own": 1}).encode()
            return ex
        server.request = request
        self.assertTrue(self.load(server))
        self.assertIn("CHANGED Task/t: the server gives back something else than was published in: status", self.text())
        self.assertIn("3 of 3 records are on the server, 1 of them changed", self.text())

    def test_active_subscriptions_are_shown_first(self):
        self.publish("uc08", {1: [entry("Subscription/s", status="active", channel={"endpoint": "https://app.example.org/x"})]})
        self.load(Server(), ("uc08",), answer="no")
        self.assertIn("app.example.org", self.text())

    def test_only_records_with_a_fixed_id_are_loaded(self):
        self.publish("uc08", {1: [{"resource": {"resourceType": "Patient", "id": "p"}, "request": {"method": "POST", "url": "Patient"}}]})
        with self.assertRaises(Refused):
            self.load(Server(), ("uc08",))

    def test_the_command(self):
        """The token comes from FHIR_TOKEN and not from the test server's API_TOKEN; the exit code; the charts of g10."""
        (self.folder / "g10/fhir/joe").mkdir(parents=True)
        (self.folder / "g10/fhir/joe/joe-bundle.json").write_text(json.dumps({"entry": [entry("Patient/joe")]}))
        (self.folder / "g10/version.json").write_text(json.dumps({"commit": "a" * 40}))
        for server, code in ((Server(), 0), (Server(refuses={"Patient/joe"}), 1)):
            with mock.patch.object(testdata, "FOLDER", self.folder), mock.patch("sys.stdin", io.StringIO("yes\n")), \
                    mock.patch("tester.own_server.HttpClient", return_value=server), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.dict("os.environ", {"API_TOKEN": "of-another-server", "FHIR_TOKEN": "mine"}):
                self.assertEqual(code, main(["load-into-server", "all", "--server", SERVER]))
            self.assertEqual({"mine"}, {call[2] for call in server.calls})
        with mock.patch.object(testdata, "FOLDER", self.folder), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, main(["load-into-server", "all", "--server", SERVER, "--up-to", "1"]))
        self.assertIn("by name", err.getvalue())

    def test_a_proxy_does_not_get_what_is_for_this_computer(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            here = f"127.0.0.1:{server.server_address[1]}"
            with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}):
                self.assertEqual(200, HttpClient().request("GET", f"http://{here}/fhir/metadata").status)
            server.shutdown()
        self.assertEqual(["/fhir/metadata"], seen)

    def test_an_answer_that_is_cut_off_is_no_answer(self):
        client = HttpClient()
        with mock.patch.object(client, "_opener") as opener:
            opener.open.side_effect = http.client.IncompleteRead(b"")
            self.assertEqual(-1, client.request("GET", "https://server.example.org").status)

    def test_a_token_that_can_not_be_sent_is_not_shown(self):
        with self.assertRaises(Refused) as e:
            self.load(Server(), token="SEC\nRET")
        self.assertNotIn("SEC", str(e.exception))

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
        for address in ("http://server.example.org/fhir", "localhost:8080/fhir", "https://user:pw@server.example.org", "https://:pw@server.example.org", "ftp://localhost",
                        "http://localhost:abc/fhir", "http://[::1/fhir", "http://localhost/my fhir", "http://localhost/fhír"):
            with self.assertRaises(Refused):
                load_into(address, ["uc01"], None, ask=self.fail, say=self.fail, http=Server(), folder=self.folder)

    def test_a_use_case_that_is_not_loaded(self):
        with self.assertRaisesRegex(testdata.DataError, "python -m tester load uc08"):
            self.load(Server(), ("uc08",))


if __name__ == "__main__":
    unittest.main()
