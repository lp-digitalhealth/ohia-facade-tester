"""The medical record screen: what it sends, what it says, and who can ask."""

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

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        self.sent.append((method, url, headers, body, bearer))
        ex = lambda status, what: Exchange(method, url, {}, "", status, {}, json.dumps(what).encode())
        if url == BRIDGE + "/360x/inbound":
            return ex(200, {"referral_id": "x", "loss_notes": ["A note"]}) if self.status == 200 else ex(self.status, {"detail": self.detail})
        entries = []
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

    def test_what_is_not_ready_or_not_there_is_not_sent(self):
        http = Http()
        for transport, why in (("v2", "does not take this transport yet"), ("fax", "no such transport"), (None, "no such transport")):
            with self.assertRaisesRegex(screen.ScreenError, why):
                made(http).prepare({"transport": transport})
        with self.assertRaisesRegex(screen.ScreenError, "not prepared"):
            made(http).send({"number": "REF-00000000"})
        self.assertEqual([], http.sent)

    def test_a_refusal_is_told_without_the_token(self):
        for http, why in ((Http(401), "refused the token"), (Http(422, "Expecting value: line 1 column 1 (char 0)"), "a version that does not take a C-CDA alone"),
                          (Http(422, f"about different patients {TOKENS[0]}"), r"answered 422. about different patients \*\*\*")):
            answer = self.go("ccda", http)[3]
            self.assertFalse(answer["accepted"])
            self.assertRegex(answer["why"], why)

    def test_following_it_to_the_server(self):
        s, http, shown, _ = self.go("ccda")
        found = s.follow(shown["number"])
        self.assertEqual(("the FHIR server", "Angela Brooks", "requested", "ServiceRequest/8"),
                         (found["where"], found["found"]["patient"], found["found"]["task_status"], found["found"]["request_at"]))
        self.assertEqual({TOKENS[1]}, {bearer for _, url, _, _, bearer in http.sent if url.startswith(SERVER)})
        http.stored = False
        self.assertIsNone(s.follow(shown["number"])["found"])
        http.stored, http.number = True, "REF-AAAAAAAA"             # somebody else's referral is not this one
        self.assertIsNone(s.follow(shown["number"])["found"])
        for odd in ("", "REF-1&_count=9", "../metadata"):
            with self.assertRaises(screen.ScreenError):
                s.follow(odd)

    def test_without_a_server_the_bridge_is_asked(self):
        http = Http()
        s = made(http, server="")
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
