"""The medical record screen: what it sends, what it says, and who can ask."""

import base64
import http.client
import json
import re
import threading
import unittest
from pathlib import Path

from tester import screen, xdm
from tester.config import Config
from tester.exchange import Exchange

BRIDGE, SERVER = "https://bridge.test", "https://fhir.test"
TOKENS = ("secret-of-the-bridge", "secret-of-the-server")
PUBLISHED = "REF-2027-008"


class Http:
    """Plays the bridge and the FHIR server. `stored`: whether the bridge passed the referral on."""

    def __init__(self, status=200, detail="", stored=True):
        self.status, self.detail, self.stored, self.sent, self.number = status, detail, stored, [], ""
        self.odd, self.answers, self.outbox = None, None, 404

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        self.sent.append((method, url, headers, body, bearer))
        ex = lambda status, what: Exchange(method, url, {}, "", status, {}, json.dumps(what).encode())
        if url == BRIDGE + "/360x/inbound":
            if self.status in (-1, 200) and self.odd is not None:
                return self.odd if isinstance(self.odd, Exchange) else ex(200, self.odd)
            return ex(200, {"referral_id": self.number, "loss_notes": ["A note " + TOKENS[0]]}) if self.status == 200 else ex(self.status, {"detail": self.detail})
        entries = []
        if url.startswith(BRIDGE + "/360x/outbox/"):
            return ex(self.outbox, {"detail": "says why."}) if self.answers is None else ex(200, {"messages": self.answers})
        if url.startswith(BRIDGE):
            return ex(200, {"resources": [{"resourceType": "Task", "id": "9", "status": "requested", "identifier": [{"value": self.number}]}] if self.stored else []})
        if self.stored:
            ident, patient = [{"system": "urn:ohia:referral-id", "value": self.number}], {"reference": "Patient/2"}
            entries = [{"resource": r} for r in (
                {"resourceType": "Task", "id": "9", "identifier": ident, "status": "requested", "businessStatus": {"text": "Referral Sent"}, "for": patient},
                {"resourceType": "ServiceRequest", "id": "8", "identifier": ident, "status": "active", "subject": patient, "reasonCode": [{"text": "Why"}]},
                {"resourceType": "Patient", "id": "1", "name": [{"family": "Wrong"}]},
                {"resourceType": "Patient", "id": "2", "name": [{"given": ["Angela"], "family": "Brooks"}], "birthDate": "1968-09-12"})]
        return ex(200, {"resourceType": "Bundle", "entry": entries})


def made(http, server=SERVER):
    return screen.Screen(Config(base_url=server, api_token=TOKENS[1], bridge_url=BRIDGE, bridge_token=TOKENS[0]), http)


class Sending(unittest.TestCase):
    def go(self, transport, http=None):
        http = http or Http()
        s = made(http)
        shown = s.prepare({"transport": transport})
        self.assertEqual([], http.sent)                      # showing sends nothing
        http.number = shown["number"]
        return s, http, shown, s.send({"number": shown["number"]})

    def test_the_document_alone_is_the_published_one_under_a_new_number(self):
        _, http, shown, answer = self.go("ccda")
        (_, _, headers, body, bearer), = http.sent
        self.assertEqual(("application/xml", TOKENS[0], True), (headers["Content-Type"], bearer, answer["accepted"]))
        published = (screen.testdata.use_case_folder("uc08") / "360x/uc08-kidney/01-request-coded/document.xml").read_bytes()
        self.assertEqual(published.replace(PUBLISHED.encode(), shown["number"].encode()), body)
        self.assertEqual(body.decode(), shown["parts"][0]["text"])          # what was shown is what was sent

    def test_the_packages(self):
        for transport, last in (("package", "C-CDA document"), ("letter", "Letter")):
            with self.subTest(transport):
                _, http, shown, _ = self.go(transport)
                self.assertEqual("application/zip", http.sent[0][2]["Content-Type"])
                read = xdm.read(http.sent[0][3])
                self.assertIn(f"ORC|NW|{shown['number']}^", read.message)
                self.assertEqual(["HL7 v2 order", last], [p["name"] for p in shown["parts"]])
                self.assertEqual([shown["parts"][1]["text"]], [d.decode() for d in read.documents.values()])

    def test_the_order_alone_is_the_published_one_under_a_new_number(self):
        _, http, shown, answer = self.go("v2")
        (_, _, headers, body, bearer), = http.sent
        self.assertEqual(("application/hl7-v2", TOKENS[0], True), (headers["Content-Type"], bearer, answer["accepted"]))
        published = (screen.testdata.use_case_folder("uc08") / "360x/uc08-kidney/01-request-coded/message.hl7").read_bytes()
        self.assertEqual(published.replace(PUBLISHED.encode(), shown["number"].encode()), body)
        self.assertEqual(["HL7 v2 order"], [p["name"] for p in shown["parts"]])
        self.assertEqual(body.decode().splitlines(), shown["parts"][0]["text"].splitlines())

    def test_what_is_not_there_is_not_sent(self):
        http = Http()
        for transport, why in (("fax", "no such transport"), (None, "no such transport")):
            with self.assertRaisesRegex(screen.ScreenError, why):
                made(http).prepare({"transport": transport})
        with self.assertRaisesRegex(screen.ScreenError, "not prepared"):
            made(http).send({"number": "REF-00000000"})
        self.assertEqual([], http.sent)

    def test_a_refusal_is_told_without_the_token(self):
        for odd in ("Expecting value: line 1 column 1 (char 0)", "an XDM package is a ZIP file"):
            self.assertRegex(self.go("v2", Http(422, odd))[3]["why"], "does not take an HL7 v2 message alone yet")
        for http, why in ((Http(401), "refused the token"), (Http(422, "Expecting value: line 1 column 1 (char 0)"), "a version that does not take a C-CDA alone"),
                          (Http(422, f"about different patients {TOKENS[0]}"), r"answered 422. about different patients \*\*\*")):
            answer = self.go("ccda", http)[3]
            self.assertFalse(answer["accepted"])
            self.assertRegex(answer["why"], why)

    def test_an_answer_that_is_not_a_bridges(self):
        for odd, accepted in (({}, False), ([1], False), ({"referral_id": "REF-OTHER"}, False),
                              (Exchange("POST", BRIDGE, {}, "", -1, error="TimeoutError: timed out"), None),
                              (Exchange("POST", BRIDGE, {}, "", -1, error="ConnectionRefusedError: refused"), False)):
            with self.subTest(odd):
                http = Http()
                http.odd = odd
                answer = self.go("ccda", http)[3]
                self.assertIs(accepted, answer["accepted"])
                self.assertRegex(answer["why"], "may have taken" if accepted is None else "address")

    def test_an_error_of_a_gateway_may_come_after_the_referral_was_taken(self):
        for status in (500, 502, 504):
            answer = self.go("ccda", Http(status, "broken"))[3]
            self.assertIsNone(answer["accepted"])
            self.assertRegex(answer["why"], f"answered {status}. broken It may still have taken")

    def test_odd_notes_do_not_break_the_answer(self):
        for notes in (5, "one note", [1, {}]):
            http, s = Http(), None
            s = made(http)
            number = s.prepare({"transport": "ccda"})["number"]
            http.odd = {"referral_id": number, "loss_notes": notes, "file": 7}
            self.assertEqual((True, [], None), (lambda a: (a["accepted"], a["notes"], a["file"]))(s.send({"number": number})))

    def test_odd_records_are_told_as_such(self):
        for entry in (["x"], [{"resource": {"resourceType": "Task", "identifier": "text"}}]):
            http = Http()
            http.request = lambda *a, **k: Exchange(*a, {}, "", 200, {}, json.dumps({"entry": entry}).encode())
            with self.assertRaisesRegex(screen.ScreenError, "not FHIR as expected"):
                made(http).follow("REF-0123ABCD")

    def test_what_is_read_of_the_stored_referral(self):
        ident = [{"value": "REF-1"}]
        got = screen.story([{"resourceType": "ServiceRequest", "id": "8", "identifier": ident, "occurrencePeriod": {"end": "2027-02-16"}, "insurance": [1, 2],
                             "reasonReference": [1, 2, 3]}], "REF-1")
        self.assertEqual(("2027-02-16", 2, 3, None), (got["seen_by"], got["insurance"], got["problems"], got["task_status"]))

    def test_a_password_in_the_address_is_not_shown(self):
        self.assertEqual("fhir.test", made(Http(), server="https://user:secret@fhir.test").about()["server"])

    def test_following_it_to_the_server(self):
        s, http, shown, _ = self.go("ccda")
        found = s.follow(shown["number"])
        self.assertEqual(("the FHIR server", "Angela Brooks", "requested", "ServiceRequest/8"),
                         (found["where"], found["found"]["patient"], found["found"]["task_status"], found["found"]["request_at"]))
        asked = [url for _, url, _, _, _ in http.sent if url.startswith(SERVER)]
        self.assertTrue(all("identifier=urn%3Aohia%3Areferral-id%7C" + shown["number"] in url for url in asked))
        self.assertIn("_include=ServiceRequest:subject", asked[1])
        self.assertEqual({TOKENS[1]}, {bearer for _, url, _, _, bearer in http.sent if url.startswith(SERVER)})
        http.stored = False
        self.assertIsNone(s.follow(shown["number"])["found"])
        http.stored, http.number = True, "REF-AAAAAAAA"             # somebody else's referral is not this one
        self.assertIsNone(s.follow(shown["number"])["found"])
        for odd in ("", "REF-1&_count=9", "../metadata"):
            with self.assertRaises(screen.ScreenError):
                s.follow(odd)

    def test_the_dentists_answer_is_collected(self):
        s, http, shown, _ = self.go("ccda")
        number = shown["number"]
        self.assertIsNone(s.follow(number)["answers"])             # a bridge that keeps none, or an older one
        for status, why in ((409, "answered 409. says why"), (502, "answered 502. says why"), (-1, "did not answer")):       # not the same as "no answer yet"
            http.outbox = status
            told, = s.follow(number)["answers"]
            self.assertRegex(told["title"], "could not be collected.*" + why)
            self.assertFalse(told["good"])
        http.answers = []
        self.assertEqual([], s.follow(number)["answers"])
        folder = screen.testdata.use_case_folder("uc08") / "360x/uc08-kidney"
        published = (folder / "04-accept/package.zip").read_bytes()
        kept = lambda package, event="accept": {"at": "2027-01-02T10:00:00+00:00", "event": event, "transaction": "PCC-55",
                                                "package": {"content_type": "application/zip", "encoding": "base64", "content": base64.b64encode(package).decode()}}
        declined = (folder / "08a-decline/package.zip").read_bytes()
        http.answers = [kept(xdm.with_number(published, PUBLISHED, number)), kept(xdm.with_number(declined, PUBLISHED, number), "decline"), kept(published), kept(b"no zip"), {"odd": 1}, None]
        got = s.follow(number)["answers"]
        self.assertEqual([("Accepted", True), ("Declined", False)], [(a["title"], a["good"]) for a in got[:2]])
        self.assertTrue(got[0]["message"].startswith("MSH|") and number in got[0]["message"] and "\r" not in got[0]["message"])
        http.answers = [kept(xdm.with_number((folder / "05-appointment-booked/package.zip").read_bytes(), PUBLISHED, number), "appointment-booked")]
        self.assertEqual("Appointment booked", s.follow(number)["answers"][0]["title"])
        for odd in got[2:]:                                        # another referral's, or nothing that can be read
            self.assertEqual((None, False), (odd["message"], odd["good"]))
        asked, = {(url, bearer) for _, url, _, _, bearer in http.sent if "/outbox/" in url}
        self.assertEqual((f"{BRIDGE}/360x/outbox/{number}", TOKENS[0]), asked)

    def test_without_a_server_the_bridge_is_asked(self):
        http = Http()
        s = made(http, server="")
        http.number = "REF-0123ABCD"
        self.assertEqual(("the bridge", "requested"), (lambda f: (f["where"], f["found"]["task_status"]))(s.follow("REF-0123ABCD")))
        http.stored = False
        self.assertIn("DRY_RUN", s.follow("REF-0123ABCD")["hint"])
        with self.assertRaises(screen.ScreenError):
            http.request = lambda *a, **k: Exchange(*a, {}, "", 401)
            s.follow("REF-0123ABCD")


class Page(unittest.TestCase):
    def setUp(self):
        self.http = Http()
        self.server = screen.serve(Config(base_url=SERVER, api_token=TOKENS[1], bridge_url=BRIDGE, bridge_token=TOKENS[0]), 0, self.http)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        self.addCleanup(c.close)
        c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
        r = c.getresponse()
        return r.status, r.read().decode()

    def test_only_this_computer_and_only_this_page(self):
        self.assertEqual("127.0.0.1", self.server.server_address[0])
        prepare = json.dumps({"transport": "ccda"})
        self.assertEqual(200, self.ask("POST", "/api/prepare", prepare, Content_Type="application/json")[0])
        self.assertEqual(403, self.ask("GET", "/api/chart", Host="evil.example")[0])
        self.assertEqual(403, self.ask("POST", "/api/prepare", prepare, Content_Type="application/json", Origin="https://evil.example")[0])
        self.assertEqual(403, self.ask("POST", "/api/prepare", prepare, Content_Type="text/plain")[0])
        self.assertEqual(400, self.ask("POST", "/api/prepare", "[]", Content_Type="application/json")[0])
        self.assertEqual(404, self.ask("GET", "/../screen.py")[0])

    def test_the_page_never_gets_a_token(self):
        number = json.loads(self.ask("POST", "/api/prepare", '{"transport":"package"}', Content_Type="application/json")[1])["number"]
        self.http.number = number
        self.assertEqual(422, self.ask("GET", "/api/follow?number=x")[0])
        said = [self.ask("POST", "/api/send", json.dumps({"number": number}), Content_Type="application/json")[1]]
        said += [self.ask("GET", p)[1] for p in ("/", "/page.js", "/page.css", "/api/about", "/api/chart", f"/api/follow?number={number}")]
        for token in TOKENS:
            self.assertNotIn(token, "".join(said))

    def test_transport_comes_first_and_no_vendor_is_named(self):
        page = "".join((Path(screen.PAGE) / f).read_text("utf-8") for f, _ in screen.FILES.values())
        self.assertLess(page.index("1. Transport"), page.index("2. Chart"))
        self.assertIsNone(re.search(r"\b(epic|cerner|oracle|mychart)\b", page, re.I))


if __name__ == "__main__":
    unittest.main()
