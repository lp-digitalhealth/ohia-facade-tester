"""The doctor's side as a screen: choose the transport, open the chart, send the referral, follow it to the FHIR server.

`python -m tester screen` serves the page of tester/page/ on this computer only. The tokens stay in this process: the page
never gets them. The patient is UC08's, from the published records; nothing is added to them.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import testdata, xdm
from .checks.bridge import FORMS, NOTHING_THERE, NUMBER, NUMBER_SYSTEM, new_number, package
from .config import Config
from .exchange import Exchange, HttpClient

PAGE = Path(__file__).resolve().parent / "page"
FILES = {"/": ("index.html", "text/html"), "/page.css": ("page.css", "text/css"), "/page.js": ("page.js", "text/javascript")}
TABLES = ("patient", "practice", "clinician", "coverage", "problem", "medication", "allergy", "visit", "document", "referral_order")
SAFE = {"Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                                   "frame-ancestors 'none'", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
MOST_HELD = 20
NEVER_LEFT = ("ConnectionRefusedError", "gaierror", "SSL")          # what failed before the referral was sent

# How a practice sends its referral. `form`: the published message it is made from.
TRANSPORTS: dict[str, dict[str, Any]] = {
    "ccda": {"title": "C-CDA alone", "what": "Only the clinical document, as a practice sends it by secure email.", "form": "coded",
             "not_carried": "A document alone has no order. The date to be seen by and the insurance do not reach the dentist as data. The dentist is told."},
    "package": {"title": "360X package with a C-CDA", "what": "An HL7 v2 order and the clinical document, in one ZIP file.", "form": "coded",
                "not_carried": None},
    "letter": {"title": "360X package with a letter", "what": "An HL7 v2 order and a plain letter that only a person can read.", "form": "plain letter",
               "not_carried": f"Problems, medications and allergies are only in the letter. The letter is sent as published and still names {NUMBER}."},
    "v2": {"title": "HL7 v2 message alone", "what": "Only the order, as a file: who, why, by when, and the insurance.", "form": "coded",
           "not_carried": "An order alone has no clinical document. Problems, medications and allergies do not reach the dentist. The dentist is told."},
}

ANSWERS = {"accept": "Accepted", "decline": "Declined", "interim": "Interim result", "outcome": "Final result", "cancel-confirmed": "Cancellation confirmed",
           "appointment-booked": "Appointment booked", "appointment-moved": "Appointment moved", "appointment-cancelled": "Appointment cancelled", "no-show": "The patient did not come"}


class ScreenError(Exception):
    """What the person at the screen should read."""


def chart() -> dict[str, Any]:
    """The kidney practice's own records, as published."""
    folder = testdata.use_case_folder("uc08") / "360x" / "uc08-kidney-records"
    rows = {}
    for table in TABLES:
        path = folder / f"{table}.json"
        if not path.is_file():
            raise testdata.DataError("The practice's records are not in the loaded version of UC08. Load it again: python -m tester load uc08")
        rows[table] = json.loads(path.read_text(encoding="utf-8"))
    by_id = {table: {r["id"]: r for r in found} for table, found in rows.items()}
    order, = rows["referral_order"]
    of_patient = lambda table: sorted((r for r in rows[table] if r["patient_id"] == order["patient_id"]), key=lambda r: r["position"])
    doctor, dentist = by_id["clinician"][order["ordered_by_id"]], by_id["clinician"][order["refer_to_id"]]
    return {"patient": by_id["patient"][order["patient_id"]], "doctor": doctor, "practice": by_id["practice"][doctor["practice_id"]],
            "dentist": dentist, "dentist_practice": by_id["practice"][dentist["practice_id"]], "problems": of_patient("problem"),
            "medications": of_patient("medication"), "allergies": of_patient("allergy"), "coverage": of_patient("coverage"),
            "visit": by_id["visit"][order["visit_id"]], "note": by_id["document"][order["document_id"]], "order": order}


def build(transport: str, number: str) -> dict[str, Any]:
    """What is sent, and how it reads. The published message, under a new referral number."""
    chosen = TRANSPORTS.get(transport)
    if not chosen:
        raise ScreenError("There is no such transport.")
    packed = package(FORMS[chosen["form"]], number)
    read = xdm.read(packed)
    (name, document), = read.documents.items()
    parts = [] if transport == "ccda" else [{"name": "HL7 v2 order", "text": re.sub(r"\r\n?", "\n", read.message)}]
    if transport != "v2":
        parts.append({"name": "Letter" if transport == "letter" else "C-CDA document", "text": document.decode("utf-8")})
    data, kind = {"ccda": (document, "application/xml"), "v2": (read.message.encode("utf-8"), "application/hl7-v2")}.get(transport, (packed, "application/zip"))
    return {"number": number, "transport": transport, "data": data, "type": kind, "size": len(data), "parts": parts}


class Screen:
    """What the page can ask for."""

    def __init__(self, cfg: Config, http: HttpClient | None = None) -> None:
        self.cfg, self.http = cfg, http or HttpClient()
        self._held: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def about(self) -> dict[str, Any]:
        host = lambda url: urllib.parse.urlsplit(url).netloc.rpartition("@")[2]
        return {"bridge": host(self.cfg.bridge_url), "server": host(self.cfg.base_url) or None,
                "transports": [{"id": k} | {n: v[n] for n in ("title", "what", "not_carried")} for k, v in TRANSPORTS.items()]}

    def prepare(self, asked: dict[str, Any]) -> dict[str, Any]:
        made = build(str(asked.get("transport")), new_number())
        with self._lock:
            self._held[made["number"]] = made
            for old in list(self._held)[:-MOST_HELD]:
                del self._held[old]
        return {k: v for k, v in made.items() if k != "data"}

    def send(self, asked: dict[str, Any]) -> dict[str, Any]:
        """Sends exactly what was shown."""
        with self._lock:
            made = self._held.get(str(asked.get("number")))
        if not made:
            raise ScreenError("This referral is not prepared any more. Order it again from the chart.")
        ex = self.http.request("POST", self.cfg.bridge_url + "/360x/inbound", body=made["data"], bearer=self.cfg.bridge_token,
                               headers={"Content-Type": made["type"], "Accept": "application/json"})
        said = ex.json() if isinstance(ex.json(), dict) else {}
        notes, file = said.get("loss_notes"), said.get("file")
        accepted: bool | None = ex.status == 200 and said.get("referral_id") == made["number"]
        why = None if accepted else self._why(ex, made["transport"])
        if ex.status == 200 and not accepted:
            why = "What answered is not a bridge, or not one that took this referral. Is the address of the bridge right?"
        elif ex.status >= 500:                         # it can come from a gateway, after the bridge took it
            accepted, why = None, why + " It may still have taken the referral. Refresh the status before you send another."
        elif ex.status == -1 and not (ex.error or "").startswith(NEVER_LEFT):
            accepted, why = None, "The bridge gave no answer in time. It may have taken the referral. Refresh the status before you send another."
        return {"number": made["number"], "accepted": accepted, "why": why, "file": self._clean(file) if isinstance(file, str) else None,
                "notes": [self._clean(n) for n in notes if isinstance(n, str)] if isinstance(notes, list) else []}

    def follow(self, number: str) -> dict[str, Any]:
        """The referral as it is stored: on the FHIR server if one is set, else as the bridge holds it."""
        if not re.fullmatch(r"REF-[0-9A-F]{8}", number):
            raise ScreenError("This is not a referral number of this screen.")
        if self.cfg.base_url:
            where, resources = "the FHIR server", self._on_the_server(number)
        else:
            ex = self.http.request("GET", f"{self.cfg.bridge_url}/episodes/{number}/inbox", headers={"Accept": "application/json"}, bearer=self.cfg.bridge_token)
            if ex.status != 200:
                raise ScreenError("No FHIR server is set (BASE_URL and API_TOKEN), and the bridge does not let its records be read from here. " + self._why(ex))
            held = ex.json()
            where, resources = "the bridge", held.get("resources") or [] if isinstance(held, dict) else []
        try:
            found = story([r for r in resources if isinstance(r, dict)], number)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise ScreenError(f"The records on {where} could not be read: they are not FHIR as expected.") from None
        return {"number": number, "where": where, "answers": self._answers(number), "found": found and {k: self._clean(v) if isinstance(v, str) else v for k, v in found.items()},
                "hint": None if found or self.cfg.base_url else NOTHING_THERE}

    def _answers(self, number: str) -> list[dict[str, Any]] | None:
        """The dentist's answers, collected from the bridge as the practice's mailbox would get them. None: this bridge keeps none."""
        ex = self.http.request("GET", f"{self.cfg.bridge_url}/360x/outbox/{number}", headers={"Accept": "application/json"}, bearer=self.cfg.bridge_token)
        said = ex.json()
        if ex.status in (401, 404, 405):               # no mailbox, an older bridge, or a gateway that does not open this. A wrong token shows when sending
            return None
        if ex.status != 200 or not isinstance(said, dict) or not isinstance(said.get("messages"), list):
            return [{"title": "The answers could not be collected. " + self._why(ex).rstrip("."), "good": False, "at": None, "message": None}]
        out = []
        for m in said["messages"]:
            try:
                package = m["package"]
                text = xdm.read(base64.b64decode(package["content"])).message if package["content_type"] == "application/zip" else package["content"]["hl7v2"]
                ours = text.startswith("MSH|") and number in [xdm.field(text, s, n, 1) for s, n in (("ORC", 2), ("SCH", 26))]
                event, at = str(m["event"]), str(m["at"])
            except (xdm.PackageError, KeyError, TypeError, ValueError, AttributeError):
                ours = False
            out.append({"title": ANSWERS.get(event, self._clean(event)), "good": event != "decline", "at": self._clean(at), "message": self._clean(re.sub(r"\r\n?", "\n", text))} if ours else
                       {"title": "An answer that can not be read, or that is about another referral", "good": False, "at": None, "message": None})
        return out

    def _on_the_server(self, number: str) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        about = urllib.parse.quote(f"{NUMBER_SYSTEM}|{number}", safe="")
        for query in (f"Task?identifier={about}", f"ServiceRequest?identifier={about}&_include=ServiceRequest:subject"):
            bundle = self._read(query)
            entries = bundle.get("entry") or []
            for e in entries if isinstance(entries, list) else []:
                r = e.get("resource") if isinstance(e, dict) else None
                if not isinstance(r, dict):
                    raise ScreenError("The FHIR server's answer could not be read: it is not FHIR as expected.")
                found[f"{r.get('resourceType')}/{r.get('id')}"] = r
        return list(found.values())

    def _read(self, query: str) -> dict[str, Any]:
        ex = self.http.request("GET", self.cfg.url("/fhir/" + query), bearer=self.cfg.api_token,
                               headers={"Accept": "application/fhir+json", "Cache-Control": "no-cache"})      # HAPI repeats an answer for a minute
        got = ex.json()
        if ex.status != 200 or not isinstance(got, dict):
            raise ScreenError(f"The FHIR server could not be read. {self._why(ex, of='The FHIR server')}")
        return got

    def _clean(self, text: str) -> str:
        for secret in filter(None, (self.cfg.bridge_token, self.cfg.api_token)):
            text = text.replace(secret, "***")
        return text

    def _why(self, ex: Exchange, transport: str = "", of: str = "The bridge") -> str:
        said = ex.json() if isinstance(ex.json(), dict) else {}
        detail = self._clean(str(said.get("detail") or ""))[:500]
        if ex.status == -1:
            return f"{of} did not answer. Is it running, and is its address right?"
        if ex.status == 401:
            return f"{of} refused the token."
        if transport in ("ccda", "v2") and ex.status == 422 and detail.startswith(("Expecting value", "an XDM package is a ZIP file", "the package cannot be opened")):
            return f"This bridge is a version that does not take {'a C-CDA' if transport == 'ccda' else 'an HL7 v2 message'} alone yet. Choose a 360X package, or update the bridge."
        return f"{of} answered {ex.status}. {detail}".strip()


def story(resources: list[dict[str, Any]], number: str) -> dict[str, Any] | None:
    """What a person wants to see of the stored records. None: there is no referral with this number."""
    mine = lambda kind: [r for r in resources if r.get("resourceType") == kind and any(i.get("value") == number for i in r.get("identifier") or [])]
    requests, tasks = mine("ServiceRequest"), mine("Task")
    if not requests and not tasks:
        return None
    request, task = (requests or [{}])[-1], (tasks or [{}])[-1]
    subject = (request.get("subject") or task.get("for") or {}).get("reference", "")
    patients = [r for r in resources if r.get("resourceType") == "Patient"]
    patient = next((p for p in patients if p.get("id") and subject.endswith(f"Patient/{p['id']}")), patients[0] if len(patients) == 1 else {})
    name = (patient.get("name") or [{}])[0]
    at = lambda r: f"{r['resourceType']}/{r['id']}" if r.get("id") else None
    state = task.get("businessStatus") or {}
    return {"patient": " ".join([*name.get("given", []), name.get("family", "")]).strip() or None, "birth_date": patient.get("birthDate"), "patient_at": at(patient) if patient else None,
            "request_at": at(request) if request else None, "request_status": request.get("status"),
            "reason": next((r.get("text") for r in request.get("reasonCode") or [] if r.get("text")), None),
            "seen_by": (request.get("occurrencePeriod") or {}).get("end"), "problems": len(request.get("reasonReference") or []),
            "insurance": len(request.get("insurance") or []), "task_at": at(task) if task else None, "task_status": task.get("status"),
            "progress": state.get("text") or next((c.get("display") for c in state.get("coding") or [] if c.get("display")), None)}


def serve(cfg: Config, port: int = 8765, http: HttpClient | None = None) -> ThreadingHTTPServer:
    """The page, on this computer only."""
    screen = Screen(cfg, http)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            if not self._from_here():
                return
            if url.path in FILES:
                name, kind = FILES[url.path]
                return self._answer(200, (PAGE / name).read_bytes(), kind + "; charset=utf-8")
            number = (urllib.parse.parse_qs(url.query).get("number") or [""])[0]
            self._do({"/api/about": screen.about, "/api/chart": chart, "/api/follow": lambda: screen.follow(number)}.get(url.path))

        def do_POST(self) -> None:
            if not self._from_here(writes=True):
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                asked = json.loads(self.rfile.read(size)) if 0 < size <= 10_000 else None
            except ValueError:
                asked = None
            if not isinstance(asked, dict):
                return self._say(400, "The page asked for something that can not be read.")
            work = {"/api/prepare": screen.prepare, "/api/send": screen.send}.get(self.path)
            self._do(work and (lambda: work(asked)))

        def _from_here(self, writes: bool = False) -> bool:
            """Another web site, open in the same browser, must not use this page's address."""
            port = self.server.server_address[1]
            here = {name + end for name in ("127.0.0.1", "localhost") for end in ([f":{port}", ""] if port == 80 else [f":{port}"])}
            origin = self.headers.get("Origin")
            good = self.headers.get("Host") in here and (not origin or origin in {"http://" + h for h in here}) and (
                not writes or (self.headers.get("Content-Type") or "").split(";")[0] == "application/json")
            if not good:
                self.close_connection = True
                self._say(403, "Only this computer's own page can ask.")
            return good

        def _do(self, work) -> None:
            if not work:
                return self._say(404, "There is nothing here.")
            try:
                self._answer(200, json.dumps(work()).encode(), "application/json")
            except (ScreenError, testdata.DataError) as e:
                self._say(422, str(e))
            except (xdm.PackageError, OSError, KeyError, ValueError, TypeError, AttributeError) as e:
                again = " Load UC08 again: python -m tester load uc08" if self.path in ("/api/chart", "/api/prepare") else ""
                self._say(500, f"The tester could not do this ({type(e).__name__}).{again}")

        def _say(self, status: int, words: str) -> None:
            self._answer(status, json.dumps({"error": words}).encode(), "application/json")

        def _answer(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            for name, value in {**SAFE, "Content-Type": kind, "Content-Length": str(len(body))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = os.name != "nt"          # on Windows it would let a second copy start on the same port

    return Server(("127.0.0.1", port), Handler)
