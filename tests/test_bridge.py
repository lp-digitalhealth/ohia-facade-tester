"""The bridge case against the real bridge, whole and broken.

The bridge is the released one (see .github/workflows/ci.yml), started here on a free port. Between it and the case stands `Between`,
which breaks one thing: it changes what the bridge gets, or what it answers. Each step must notice what it is there for.
"""

import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tester import testdata, xdm
from tester.__main__ import _cases_for_this_setup, main
from tester.checks import bridge as case
from tester.config import Config, ConfigError, from_env
from tester.exchange import HttpClient
from tester.runner import run_cases

TOKEN = "unit-test-token-of-the-bridge"
THERE = importlib.util.find_spec("ode_adapter") is not None and importlib.util.find_spec("uvicorn") is not None


class Between(HttpClient):
    """Passes everything on. `asked` may change what the bridge gets, `said` what the case hears."""

    def __init__(self, asked=None, said=None):
        super().__init__()
        self.asked, self.said, self.sent = asked, said, []

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        path = re.sub(r"^https?://[^/]+", "", url)
        self.sent.append((method, path))
        if self.asked:
            body, bearer = self.asked(path, body, bearer)
        ex = super().request(method, url, headers=headers, body=body, bearer=bearer)
        if self.said and isinstance(ex.json(), dict):
            changed = self.said(path, ex.json())
            if changed is not None:
                ex = replace(ex, response_body=json.dumps(changed).encode())
        return ex


def held(change):
    """Breaks what the bridge stored: `change` gets the list of resources. The bridge's answer shows the same."""
    def said(path, answer):
        if path.endswith("/inbox") and answer.get("resources"):
            answer["resources"] = change(answer["resources"])
        if path == "/360x/inbound" and answer.get("bundle"):
            entries = change([{**e["resource"], "_at": e["fullUrl"]} for e in answer["bundle"]["entry"]])
            answer["bundle"]["entry"] = [{"fullUrl": r.pop("_at"), "resource": r} for r in entries]
        return answer
    return said


def without(kind, nth=0):
    def change(resources):
        same = [r for r in resources if r["resourceType"] == kind]
        return [r for r in resources if len(same) <= nth or r is not same[nth]]
    return held(change)


def edit(kind, **fields):
    return held(lambda resources: [{**r, **fields} if r["resourceType"] == kind else r for r in resources])


def replaced(old, new):
    return held(lambda resources: json.loads(json.dumps(resources, ensure_ascii=False).replace(old, new)))


def packed(change, only=""):
    """Breaks the packages that the bridge makes for the doctor: `change` gets and gives the ZIP file."""
    def said(path, answer):
        if "packaged" in answer and answer.get("event", "").startswith(only):
            data = change(base64.b64decode(answer["packaged"]["content"]))
            answer["packaged"]["content"] = base64.b64encode(data).decode()
        return answer
    return said


def in_message(old, new):
    def change(message):
        return re.sub(old, new, message)
    return packed(lambda data: xdm.with_message(data, change))


def in_note(old, new):
    def change(data):
        files = xdm.files_of(data)
        at = xdm._index_name(files)
        index = files[at].decode()
        for entry in xdm._entries(index):
            name = at[:-len(xdm.INDEX)] + xdm._slot(entry, "URI")
            files[name] = files[name].replace(old, new)
            index = index.replace(entry, xdm._size_and_hash(entry, files[name]))
        files[at] = index.encode()
        return xdm.zip_of(files)
    return packed(change)


def in_index(old, new):
    return packed(lambda data: xdm.zip_of({n: d.replace(old, new) if n.endswith(xdm.INDEX) else d for n, d in xdm.files_of(data).items()}))


def more(kind, **fields):
    """One more resource, made from the first of this kind."""
    return held(lambda resources: [*resources, *({**r, **fields} for r in [r for r in resources if r["resourceType"] == kind][:1])])


def codes(kind, element, change):
    return held(lambda resources: [{**r, element: change(r[element])} if r["resourceType"] == kind else r for r in resources])


def practices_swapped(resources):
    request = next(r for r in resources if r["resourceType"] == "ServiceRequest")
    return [{**r, "requester": request["performer"][0], "performer": [request["requester"]]} if r is request else r for r in resources]


def answer_without(field):
    return lambda path, answer: {k: v for k, v in answer.items() if k != field}


def codes_exchanged(resources):
    same = [r for r in resources if r["resourceType"] == "Condition"]
    coded = [r["code"].get("coding", []) for r in same]
    return [{**r, "code": {**r["code"], "coding": coded[same.index(r) - 1]}} if r in same else r for r in resources]


def damaged_note(data):
    return xdm.zip_of({n: d.replace(b"abscess", b"absces") if n.endswith("DOC00002.XML") else d for n, d in xdm.files_of(data).items()})


@unittest.skipUnless(THERE or os.environ.get("CI"), "the bridge is not installed: see the README, 'Tests'")
class BridgeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        settings = {"FHIR_BACKEND": "file", "IHE_CODEC": "xdm-zip", "IHE_TRANSPORT": "capture", "INBOUND_TOKEN": TOKEN}
        env = {**os.environ, **{f"ODE_ADAPTER_{k}": v for k, v in settings.items()}}
        bridge = subprocess.Popen([sys.executable, "-m", "uvicorn", "ode_adapter.app:app", "--port", str(port), "--log-level", "warning"], cwd=folder.name, env=env)
        cls.addClassCleanup(bridge.wait)
        cls.addClassCleanup(bridge.terminate)
        cls.cfg = Config(base_url="", api_token="", bridge_url=f"http://127.0.0.1:{port}", bridge_token=TOKEN)
        for _ in range(100):
            if HttpClient().request("GET", cls.cfg.bridge_url + "/healthz").status == 200:
                return
            time.sleep(0.1)
        raise RuntimeError("the bridge did not start")

    def run_with(self, asked=None, said=None):
        between = Between(asked, said)
        report = run_cases(["bridge"], self.cfg, between)
        return {s["id"]: s for s in report["cases"][0]["steps"]}, between, report

    def test_the_bridge_passes(self):
        steps, _, report = self.run_with()
        self.assertEqual({}, {i: s["problems"] for i, s in steps.items() if not s["passed"]})
        self.assertNotIn(TOKEN, json.dumps(report))

    def test_every_step_notices_a_bridge_that_is_broken_there(self):
        real = case.package

        def takes_any_token(path, body, bearer):
            return body, TOKEN

        def repairs(path, body, bearer):
            """As a bridge that does not look: it gets the message as it should have been."""
            if path == "/360x/inbound" and not self.good(body):
                try:
                    index = next(d for n, d in xdm.files_of(body).items() if n.endswith(xdm.INDEX)).decode()
                    return real(case.FORMS["coded"], xdm._slot(index, xdm.REFERRAL_IDS).split("^")[0]), bearer
                except xdm.PackageError:
                    pass        # cut in half: nobody can read that
            return body, bearer

        def forgets_the_first(path, body, bearer):
            """As a bridge that reads a cancellation without comparing the patient."""
            if isinstance(body, bytes) and path == "/360x/inbound" and self.good(body) and "^Another" in xdm.read(body).message.replace("Test^", "^"):
                return real("08f-cancel-request", self.number(body)), bearer
            return body, bearer

        second = {}

        def twice(path, answer):
            if path.endswith("/inbox") and answer.get("resources"):
                second[path] = second.get(path, 0) + 1
                answer["resources"] = answer["resources"] * (1 if second[path] < 3 else 2)
            return answer

        def ignores_the_zone(path, body, bearer):
            return re.sub(rb"(T\d\d:\d\d:\d\d)[+-]\d\d:\d\d", rb"\1+00:00", body) if path == "/ode/appointment-event" else body, bearer

        def selects(**other):
            return lambda path, answer: {**answer, "selected": {**answer["selected"], **other}} if path == "/plugins" else answer

        def says_not(words):
            return lambda path, answer: json.loads(json.dumps(answer, ensure_ascii=False).replace(words, ""))

        invented = {"coding": [{"system": "http://snomed.info/sct", "code": "91936005"}]}
        note = {"content": [{"attachment": {"data": "QQ=="}}]}
        report = next(r for r in case.dentists_records(6) if r["resourceType"] == "DiagnosticReport")["presentedForm"][0]["data"].encode()
        extra = b'<entry><observation><value code="K05.6" codeSystem="2.16.840.1.113883.6.90"/></observation></entry></section>'
        #         a bridge that ...                     fails in  with these words                 what it gets, what it says
        broken = [("sends its answers on", "K01", "sends its answers on", None, selects(transport="http")),
                  ("writes no package", "K01", "does not write real 360X", None, selects(codec="json-envelope")),
                  ("takes any token", "K02", "expected HTTP 401", takes_any_token, None),
                  # ---- the referral
                  ("loses the patient", "K07", "one Patient", None, without("Patient")),
                  ("loses the task", "K03", "one Task", None, without("Task")),
                  ("loses the request", "K06", "one ServiceRequest", None, without("ServiceRequest")),
                  ("loses the doctor", "K05", "The doctor who refers", None, without("Practitioner")),
                  ("loses a practice", "K06", "The practice that sends", None, without("Organization")),
                  ("loses an insurance", "K03", "insurances", None, without("Coverage")),
                  ("loses a plan", "K04", "insurances", None, edit("Coverage", **{"class": []})),
                  ("changes a payer", "K03", "insurances", None, replaced('"Humana Dental"', '"Humana"')),
                  ("loses a problem", "K03", "Problems: 'End-stage", None, without("Condition")),
                  ("loses the last medication", "K03", "Medications: 'Epoetin", None, without("MedicationRequest", 9)),
                  ("loses the allergies", "K04", "Allergies: 'No known", None, without("AllergyIntolerance")),
                  ("loses the note", "K05", "not attached", None, without("DocumentReference")),
                  ("shortens a medication", "K04", "Medications: 'Aspirin (low", None, replaced("Aspirin (low dose, daily, over the counter)", "Aspirin")),
                  ("changes the reason", "K07", "reason for the referral", None, replaced("treat any oral infection", "treat oral infections")),
                  ("changes the date", "K05", "be seen by", None, replaced('"end": "2027-02-16"', '"end": "2027-02-17"')),
                  ("changes the date of birth", "K06", "date of birth", None, edit("Patient", birthDate="1968-12-09")),
                  ("changes the chart number", "K03", "chart number", None, replaced("KHC-0061142", "KHC-0061143")),
                  ("changes the address", "K03", "address", None, replaced("2714 Hackberry Street", "2714 Hackberry")),
                  ("changes the phone number", "K07", "phone number", None, edit("Patient", telecom=[{"value": "513-555-0100"}])),
                  ("changes the doctor's name", "K03", "The doctor who refers", None, replaced('"Voss"', '"Vos"')),
                  ("changes the attached note", "K07", "not attached", None, edit("DocumentReference", **note)),
                  ("changes the attached PDF", "K06", "not attached", None, edit("DocumentReference", **note)),
                  ("attaches the note twice", "K05", "more than once", None, more("DocumentReference", id="x")),
                  ("exchanges the practices", "K03", "The practice that sends", None, held(practices_swapped)),
                  ("gives a problem to another patient", "K04", "not about the patient", None, edit("Condition", subject={"reference": "Patient/other"})),
                  ("gives the note to another patient", "K05", "not about the patient", None, edit("DocumentReference", subject={"reference": "Patient/other"})),
                  ("loses all codes", "K03", "in the note http://hl7.org/fhir/sid/icd-10-cm|N18.6, http://snomed.info/sct|433146000", None, codes("Condition", "code", lambda c: {"text": c["text"]})),
                  ("exchanges the codes", "K03", "has the codes", None, held(codes_exchanged)),
                  ("adds a code to a problem", "K04", "has the codes None|N18.6", None, codes("Condition", "code", lambda c: {**c, "coding": [{"code": "N18.6"}]})),
                  ("adds a code to the allergy", "K04", "has the codes http://snomed.info/sct|91936005", None, codes("AllergyIntolerance", "code", lambda c: {**c, **invented})),
                  ("gives the allergy another code", "K03", "has the codes http://snomed.info/sct|91936005", None, codes("AllergyIntolerance", "code", lambda c: {**c, **invented})),
                  ("adds a code to the reason", "K07", "ServiceRequest: the code K05.6", None, edit("ServiceRequest", reasonCode=[{"coding": [{"code": "K05.6"}]}])),
                  ("invents a medication", "K03", "'Warfarin 5 mg' is not in the note", None, more("MedicationRequest", medicationCodeableConcept={"text": "Warfarin 5 mg"})),
                  ("names the wrong code system", "K03", "has the codes http://snomed.info/sct|433146000, http://snomed.info/sct|N18.6", None,
                   replaced('"http://hl7.org/fhir/sid/icd-10-cm"', '"http://snomed.info/sct"')),
                  ("adds a record of its own", "K05", "could be: Observation", None, held(lambda rs: [*rs, {"resourceType": "Observation", "_at": "x"}])),
                  ("adds a dose", "K04", "has dosageInstruction", None, edit("MedicationRequest", dosageInstruction=[{"text": "10 tablets"}])),
                  ("adds a file", "K07", "did not send", None, more("DocumentReference", id="x", **note)),
                  ("adds a note to the request", "K03", "'Patient refuses.'", None, edit("ServiceRequest", note=[{"text": "Patient refuses."}])),
                  ("loses the links to the rest", "K03", "Nothing leads from the ServiceRequest to: AllergyIntolerance", None, edit("ServiceRequest", supportingInfo=[])),
                  ("points the task to another request", "K06", "(focus)", None, edit("Task", focus={"reference": "ServiceRequest/other"})),
                  ("changes the time of an insurance", "K03", "insurances", None, edit("Coverage", period={"start": "2020-01-01"})),
                  ("stores a problem twice", "K04", "there 2 times", None, more("Condition")),
                  ("says that a problem is refuted", "K03", "refuted", None, edit("Condition", verificationStatus={"coding": [{"code": "refuted"}]})),
                  ("says that a medicine is stopped", "K04", "stopped", None, edit("MedicationRequest", status="stopped")),
                  ("says nothing about what is lost", "K08", "has no notes", None, answer_without("loss_notes")),
                  ("does not name a medicine without a code", "K08", "'Cinacalcet'", None, says_not("Cinacalcet")),
                  ("does not say that a PDF was not read", "K08", "nobody read the PDF", None, says_not("did not read its text")),
                  ("stores a second referral", "K09", "The second time", None, twice),
                  ("does not say that it had the referral", "K09", "already_received", None, answer_without("action")),
                  # ---- the answers
                  ("sends no package", "K10", "holds no 360X package", None, answer_without("packaged")),
                  ("answers with another order status", "K10", "The order status", None, in_message(r"\|IP\r", "|CM\r")),
                  ("answers about another patient", "K10", "The patient name", None, in_message("Brooks", "Brook")),
                  ("answers under another number", "K10", "The referral number", None, in_message("REF-", "REX-")),
                  ("answers another practice", "K11", "The receiver", None, in_message(r"2\.999\.360\.8\.1\^ISO", "2.999.360.8.9^ISO")),
                  ("answers as another practice", "K11", "The sender", None, in_message(r"Northside Health Center", "Another")),
                  ("addresses the package to nobody", "K10", "is addressed to", None, in_index(b"The Kidney and Hypertension Center^", b"^")),
                  ("uses another mailbox", "K13", "is addressed to", None, in_index(b"referrals@direct.khc", b"referrals@direct.other")),
                  ("gives the index another patient", "K10", "index of the package is not about", None, in_index(b"KHC-0061142", b"KHC-0061143")),
                  ("damages its own package", "K12", "can not be used", None, packed(damaged_note)),
                  ("moves the visit", "K11", "date and time of the visit", None, in_message("20270204150000", "20270204160000")),
                  ("ignores the time zone", "K11", "date and time of the visit", ignores_the_zone, None),
                  ("books with the wrong event", "K11", "The event", None, in_message(r"SIU\^S12", "SIU^S13")),
                  ("writes the note about another patient", "K12", "not about the patient", None, in_note(b"<given>Angela", b"<given>Anna")),
                  ("shortens a finding", "K12", "Periodontal examination: Probing", None, in_note(b"horizontal bone loss", b"")),
                  ("exchanges two findings", "K12", "Dentition: 28 teeth", None, in_note(b"Dentition = 28 teeth present", b"Dentition = Probing depths")),
                  ("loses a diagnosis", "K12", "'Retained roots, tooth #3'", None, in_note(b"Retained roots", b"Roots")),
                  ("denies a diagnosis", "K12", "The note denies this", None, in_note(b"Problem: Periapical", b"Ruled out: Periapical")),
                  ("denies a treatment", "K13", "The note denies this", None, in_note(b"(CDT): Extraction", b"(CDT), not done: Extraction")),
                  ("names another tooth", "K13", "another tooth", None, in_note(b"(Tooth #19)", b"(Tooth #3)")),
                  ("adds a code to the answer", "K12", "The code K05.6", None, in_note(b"</section>", extra)),
                  ("sends the interim result as the outcome", "K12", "The order status", None, in_message(r"\|A\r", "|CM\r")),
                  ("turns no into yes", "K13", "Active oral infection: no", None, in_note(b"infection = no", b"infection = yes")),
                  ("says that it has not healed", "K13", "#19: Healed", None, in_note(b"= Healed", b"= not Healed")),
                  ("loses the conclusion", "K13", "The conclusion", None, in_note(b"No active oral infection.", b"")),
                  ("loses the attached report", "K13", "is not in the note as the dentist", None, in_note(report[:40], b"")),
                  ("sends the outcome as an interim result", "K13", "The order status", None, in_message(r"\|CM\r", "|A\r")),
                  # ---- cancellation, and what must be refused
                  ("cancels for another patient", "K14", "expected HTTP 422", forgets_the_first, None),
                  ("loses the request to cancel", "K15", "found 0", None, held(lambda rs: [r for r in rs if not case._is_cancellation(r)])),
                  ("loses the reason of the cancellation", "K15", "in the practice's words", None, replaced("Patient chose another dentist", "")),
                  ("cancels another referral", "K15", "does not point to the Task", None, replaced('"focus": {"reference": "Task/', '"focus": {"reference": "Task/x')),
                  ("cancels for the wrong patient", "K15", "about the patient", None, replaced('"for": {"display": "Angela Brooks"}', '"for": {"display": "Other"}')),
                  ("cancels in the name of another", "K15", "doctor who asks", None, replaced('"requester": {"display": "Helen Voss"}', '"requester": {"display": "Samuel Okafor"}')),
                  ("cancels at once", "K15", "cancelled at once", None, held(lambda rs: [{**r, "status": "revoked"} if r["resourceType"] == "ServiceRequest" else r for r in rs])),
                  ("takes a damaged package", "K16", "changed on the way", repairs, None)]
        self.assertEqual({f"K{n:02d}" for n in range(1, 17)}, {step for _, step, *_ in broken})
        for what, step, words, asked, said in broken:
            second.clear()
            with self.subTest(what):
                steps, between, _ = self.run_with(asked, said)
                self.assertIn(words, " ".join(steps[step]["problems"]), f"A bridge that {what}: step {step}")
                self.assertFalse(any("failed to run" in p for s in steps.values() for p in s["problems"]), "a check crashed")
                if step == "K01":
                    self.assertEqual([("GET", "/plugins")], between.sent, "nothing may be sent to a bridge that is not ready")

    @staticmethod
    def good(body):
        try:
            return bool(xdm.read(body))
        except xdm.PackageError:
            return False

    @staticmethod
    def number(body):
        return xdm.read(body).referral.split("^")[0]

    def test_a_dead_bridge_is_no_crash(self):
        report = run_cases(["bridge"], replace(self.cfg, bridge_url="http://127.0.0.1:9"))
        self.assertEqual(0, report["summary"]["passed"])
        self.assertIn("no answer", report["cases"][0]["steps"][0]["problems"][0])


class Packages(unittest.TestCase):
    """Only the number changes, and the index fits. The published files stay as they are."""

    def test_only_the_number_changes(self):
        for folder in [f for f in case.FORMS.values() if not f.startswith("03c")] + ["08f-cancel-request"]:
            published = (case._messages() / folder / "package.zip").read_bytes()
            made = case.package(folder, "REF-ABCD1234")
            was, now = xdm.read(published), xdm.read(made)
            self.assertEqual(was.message, now.message.replace("REF-ABCD1234", case.NUMBER))
            self.assertEqual(was.documents, {n: d.replace(b"REF-ABCD1234", case.NUMBER.encode()) for n, d in now.documents.items()})
            self.assertEqual("REF-ABCD1234", now.referral.split("^")[0])
            self.assertNotIn(case.NUMBER.encode(), xdm.files_of(made)["IHE_XDM/SUBSET01/METADATA.XML"])

    def test_a_package_with_other_content_has_other_ids(self):
        def ids(data):
            index = xdm.files_of(data)["IHE_XDM/SUBSET01/METADATA.XML"].decode()
            defined = re.findall(r'\bid="(urn:uuid:[^"]+)"', index)
            for used in re.findall(r'(?:classifiedObject|registryObject|sourceObject|targetObject)="(urn:uuid:[^"]+)"', index):
                self.assertIn(used, defined)
            return {*defined, *re.findall(r'value="(2\.25\.\d+)"', index)}
        order, letter = "03a-request-text-in-ccda", "03c-request-plain-letter"
        cancel = case.package("08f-cancel-request", "REF-ABCD1234")
        made = [(case._messages() / order / "package.zip").read_bytes(), case.package(order, "REF-ABCD1234"), case.package(order, "REF-ABCD1235"),
                case.package(letter, "REF-ABCD1234"), cancel, xdm.with_words(cancel, {"KHC-0061142": "TEST-0000001"})]
        found = [ids(m) for m in made]
        self.assertEqual(sum(map(len, found)), len(set().union(*found)))
        self.assertEqual(ids(case.package(order, "REF-ABCD1234")), found[1], "the same package again is the same package")
        self.assertNotIn(b"KHC-0061142", b"".join(xdm.files_of(made[-1]).values()))

    def test_the_letter_is_packed_as_published(self):
        now = xdm.read(case.package("03c-request-plain-letter", "REF-ABCD1234"))
        at = case._messages() / "03c-request-plain-letter"
        self.assertEqual({"DOC00002.TXT": (at / "letter.txt").read_bytes()}, now.documents)
        self.assertEqual((at / "message.hl7").read_bytes().decode(), now.message.replace("REF-ABCD1234", case.NUMBER))

    def test_a_package_with_a_wrong_index_is_not_read(self):
        files = xdm.files_of(case.package("01-request-coded", case.NUMBER))
        for name, data in (("DOC00002.XML", b"other"), ("DOC00001.HL7", b"MSH|")):
            with self.assertRaises(xdm.PackageError):
                xdm.read(xdm.zip_of({n: data if n.endswith(name) else d for n, d in files.items()}))

    def test_the_dentists_records(self):
        self.assertEqual(8, len(case.dentists_records(5)))
        self.assertIn("DiagnosticReport", {r["resourceType"] for r in case.dentists_records(6)})


class Settings(unittest.TestCase):
    def test_the_bridge_case_needs_no_test_server(self):
        cfg = from_env({"BRIDGE_URL": "http://localhost:8000/", "BRIDGE_TOKEN": "t"}, server=False, bridge=True)
        self.assertEqual(("http://localhost:8000", "t"), (cfg.bridge_url, cfg.bridge_token))
        self.assertNotIn("'t'", repr(cfg))

    def test_which_cases_run_without_a_name(self):
        for env, bridge, server in (({}, False, True), ({"BASE_URL": "x"}, False, True), ({"BRIDGE_URL": "x"}, True, False),
                                    ({"BASE_URL": "x", "BRIDGE_URL": "x"}, True, True)):
            with mock.patch.dict("os.environ", env, clear=True):
                cases = _cases_for_this_setup()
            self.assertEqual((bridge, server), ("bridge" in cases, "baseline" in cases), env)

    def test_without_the_use_case_nothing_is_sent(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(testdata, "FOLDER", Path(empty)), mock.patch("tester.__main__.run_cases") as run, \
                mock.patch.dict("os.environ", {"BRIDGE_URL": "http://localhost:8000", "BRIDGE_TOKEN": "t"}, clear=True), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(2, main(["run", "--case", "bridge"]))
        self.assertIn("python -m tester load uc08", err.getvalue())
        run.assert_not_called()

    def test_what_is_refused(self):
        for env in ({"BRIDGE_TOKEN": "t"}, {"BRIDGE_URL": "http://localhost:8000"}, {"BRIDGE_URL": "http://bridge.example.org", "BRIDGE_TOKEN": "t"},
                    {"BRIDGE_URL": "localhost:8000", "BRIDGE_TOKEN": "t"}, {"BRIDGE_URL": "https://a:b@bridge.example.org", "BRIDGE_TOKEN": "t"},
                    {"BRIDGE_URL": "http://localhost:8000?code=x", "BRIDGE_TOKEN": "t"}):
            with self.assertRaises(ConfigError):
                from_env(env, server=False, bridge=True)


if __name__ == "__main__":
    unittest.main()
