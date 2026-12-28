"""bridge checks: a team's 360X bridge, tested with the published messages and records of UC08 (the kidney referral).

The case plays both sides: the kidney practice that sends 360X, and the dental system that calls the bridge when something
happens. It needs only the bridge. What is expected comes from the published messages, never from the bridge.

The case WRITES: it leaves five invented referrals on the bridge. Each run uses new referral numbers, because a bridge rightly
refuses a new request under a number that is already in treatment. Use it only on a bridge for tests.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import xdm
from ..exchange import Exchange
from ..runner import Context, Outcome, check
from ..testdata import interaction_bundle, use_case_folder

NUMBER = "REF-2027-008"         # the referral number in every published message and record of UC08
NUMBER_SYSTEM = "urn:ohia:referral-id"
DENTIST = "role-samuel-okafor-dental"
FORMS = {"coded": "01-request-coded", "text": "02-request-semi-structured", "letter in a C-CDA": "03a-request-text-in-ccda",
         "PDF in a C-CDA": "03b-request-pdf-in-ccda", "plain letter": "03c-request-plain-letter"}
ZIP = {"Content-Type": "application/zip", "Accept": "application/json"}
JSON = {"Content-Type": "application/json", "Accept": "application/json"}
NOTHING_THERE = "The bridge holds no FHIR for it. If its setting ODE_ADAPTER_DRY_RUN is true, it stores nothing: set it to false, or use the file backend."


# ---- the published data ---------------------------------------------------------------------------

def _messages() -> Path:
    return use_case_folder("uc08") / "360x" / "uc08-kidney"


def _published(folder: str) -> str:
    return (_messages() / folder / "message.hl7").read_bytes().decode("utf-8")


def new_number() -> str:
    return "REF-" + uuid.uuid4().hex[:8].upper()


def package(folder: str, number: str) -> bytes:
    """A published message as a package, under this run's number. 03c is published without one, so it is packed here."""
    at = _messages() / folder
    if (at / "package.zip").is_file():
        data = (at / "package.zip").read_bytes()
    else:
        around = (_messages() / FORMS["letter in a C-CDA"] / "package.zip").read_bytes()
        data = xdm.with_letter(around, (at / "message.hl7").read_bytes(), (at / "letter.txt").read_bytes())
    return xdm.with_number(data, NUMBER, number)


def _records(interaction: int) -> dict[str, dict[str, Any]]:
    return {f"{e['resource']['resourceType']}/{e['resource']['id']}": e["resource"] for e in interaction_bundle("uc08", interaction)["entry"]}


def dentists_records(interaction: int) -> list[dict[str, Any]]:
    """What the dentist adds in this interaction: findings, diagnoses, treatment, the report."""
    before = _records(interaction - 1)
    return [r for a, r in _records(interaction).items() if a not in before and DENTIST in json.dumps(r)
            and r["resourceType"] not in ("Task", "Encounter", "Provenance")]


def task(number: str, file: str) -> dict[str, Any]:
    """The published Task of the referral, under this run's number."""
    return json.loads((use_case_folder("uc08") / "fhir" / "interactions" / file).read_text(encoding="utf-8").replace(NUMBER, number))


# ---- talking to the bridge --------------------------------------------------------------------------

def _call(ctx: Context, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None, token: str | None = "") -> Exchange:
    return ctx.http.request(method, ctx.cfg.bridge_url + path, headers=headers or {"Accept": "application/json"}, body=body,
                            bearer=ctx.cfg.bridge_token if token == "" else token)


def _send(ctx: Context, data: bytes, token: str | None = "") -> Exchange:
    return _call(ctx, "POST", "/360x/inbound", data, ZIP, token)


def _tell(ctx: Context, path: str, body: dict[str, Any]) -> Exchange:
    return _call(ctx, "POST", path, json.dumps(body).encode("utf-8"), JSON)


def _object(ex: Exchange) -> dict[str, Any]:
    got = ex.json()
    return got if isinstance(got, dict) else {}


def _why(ex: Exchange) -> str:
    return ex.error or str(_object(ex).get("detail") or "")[:300]


def _ok(ex: Exchange, problems: list[str]) -> bool:
    if ex.status != 200:
        problems.append(f"Expected HTTP 200, got {ex.status if ex.status > 0 else 'no answer'}. {_why(ex)}".strip())
    return ex.status == 200


def _held(ctx: Context, number: str) -> list[dict[str, Any]] | None:
    """The FHIR that the bridge holds for this referral, read back from where it wrote it. None: it does not say."""
    ex = _call(ctx, "GET", f"/episodes/{number}/inbox")
    resources = _object(ex).get("resources")
    return resources if ex.status == 200 and isinstance(resources, list) else None


def _nothing_held(ctx: Context, number: str, problems: list[str]) -> None:
    held = _held(ctx, number)
    if held is None:
        problems.append("The bridge does not say what it holds for the refused referral, so this can not be checked.")
    elif held:
        problems.append(f"The bridge refused the message, but holds {len(held)} records of it.")


def _ready(ctx: Context, problems: list[str]) -> bool:
    if not ctx.state.get("bridge_ready"):
        problems.append("Not run: the bridge is not ready for this case. See step K01.")
    return bool(ctx.state.get("bridge_ready"))


def _referral(ctx: Context, form: str, problems: list[str]) -> str | None:
    """The number of the referral that was sent in this form, or None with a problem that names the reason."""
    if not _ready(ctx, problems):
        return None
    sent = ctx.state.get("bridge_sent", {}).get(form)
    if sent is None:
        problems.append(f"Not run: the bridge did not take the referral in the form '{form}'. See its step.")
    return sent


# ---- the bridge is there ------------------------------------------------------------------------------

@check("K01")
def ready(ctx: Context) -> Outcome:
    ex = _call(ctx, "GET", "/plugins")
    problems: list[str] = []
    if _ok(ex, problems):
        chosen = _object(ex).get("selected") or {}
        if chosen.get("transport") != "capture":
            problems.append(f"This bridge sends its answers on (ODE_ADAPTER_IHE_TRANSPORT is {chosen.get('transport')!r}). The case makes answers to an invented "
                            "practice, so set it to capture for the test. Nothing was sent.")
        if chosen.get("codec") != "xdm-zip":
            problems.append(f"This bridge does not write real 360X packages (ODE_ADAPTER_IHE_CODEC is {chosen.get('codec')!r}). Set it to xdm-zip.")
    ctx.state["bridge_ready"] = not problems
    return Outcome(ex, problems)


@check("K02")
def wrong_token(ctx: Context) -> Outcome:
    problems: list[str] = []
    if not _ready(ctx, problems):
        return Outcome(None, problems)
    number = new_number()
    ex = None
    for token, words in ((None, "without a token"), ("wrong-" + uuid.uuid4().hex, "with a wrong token")):
        ex = _send(ctx, package(FORMS["coded"], number), token)
        if ex.status != 401:
            problems.append(f"A referral {words}: expected HTTP 401, got {ex.status}.")
    _nothing_held(ctx, number, problems)
    return Outcome(ex, problems)


# ---- the referral, in each of its forms -----------------------------------------------------------------

def _of(resources: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [r for r in resources if isinstance(r, dict) and r.get("resourceType") == kind]


def _identifiers(r: dict[str, Any]) -> set[tuple[str, str]]:
    return {(i.get("system", ""), i.get("value", "")) for i in r.get("identifier", [])}


def _date(v2: str) -> str:
    return f"{v2[:4]}-{v2[4:6]}-{v2[6:8]}"


def _attached(resources: list[dict[str, Any]]) -> list[bytes]:
    found = []
    for r in _of(resources, "DocumentReference"):
        for content in r.get("content", []):
            try:
                found.append(base64.b64decode((content.get("attachment") or {}).get("data") or "", validate=True))
            except (binascii.Error, ValueError):
                pass
    for r in _of(resources, "Binary"):
        try:
            found.append(base64.b64decode(r.get("data") or "", validate=True))
        except (binascii.Error, ValueError):
            pass
    return found


def compare_with_order(message: str, resources: list[dict[str, Any]], number: str) -> list[str]:
    """What the published order says and the stored FHIR does not."""
    problems: list[str] = []
    patients, requests, tasks = _of(resources, "Patient"), _of(resources, "ServiceRequest"), _of(resources, "Task")
    for kind, found in (("Patient", patients), ("ServiceRequest", requests), ("Task", tasks)):
        if len(found) != 1:
            problems.append(f"Expected one {kind}, found {len(found)}.")
    if problems:
        return problems
    (patient,), (request,), (work,) = patients, requests, tasks
    name = (patient.get("name") or [{}])[0]
    family, given = xdm.field(message, "PID", 5, 1), xdm.field(message, "PID", 5, 2)
    if name.get("family") != family or given not in (name.get("given") or []):
        problems.append(f"The patient's name is not {given} {family}.")
    if patient.get("birthDate") != _date(xdm.field(message, "PID", 7)):
        problems.append("The patient's date of birth is not the one in the order.")
    if patient.get("gender") != {"F": "female", "M": "male"}.get(xdm.field(message, "PID", 8)):
        problems.append("The patient's sex is not the one in the order.")
    chart = (f"urn:oid:{xdm.field(message, 'PID', 3, 4).split('&')[1]}", xdm.field(message, "PID", 3, 1))
    if chart not in _identifiers(patient):
        problems.append(f"The patient does not have the practice's chart number {chart[1]}.")
    for r in (request, work):
        if (NUMBER_SYSTEM, number) not in _identifiers(r):
            problems.append(f"The {r['resourceType']} does not have the referral number.")
    if work.get("status") != "requested" or request.get("status") != "active":
        problems.append(f"A new referral is an active ServiceRequest and a requested Task, not {request.get('status')} and {work.get('status')}.")
    reason = xdm.field(message, "OBR", 31, 2)
    said = [(request.get("code") or {}).get("text"), *(c.get("text") for c in request.get("reasonCode", []))]
    if reason not in said:
        problems.append("The reason for the referral is not in the ServiceRequest in the doctor's own words.")
    if (request.get("occurrencePeriod") or {}).get("end") != _date(xdm.field(message, "TQ1", 8)):
        problems.append(f"The ServiceRequest does not say that the patient should be seen by {_date(xdm.field(message, 'TQ1', 8))}.")
    organizations = _of(resources, "Organization")
    for number_of_field, who in ((4, "sends"), (6, "receives")):
        title, oid = xdm.field(message, "MSH", number_of_field, 1), xdm.field(message, "MSH", number_of_field, 2)
        if not any(o.get("name") == title and any(oid in value for _, value in _identifiers(o)) for o in organizations):
            problems.append(f"The practice that {who} the referral, {title}, is not there with its OID.")
    doctor = xdm.field(message, "ORC", 12, 1)
    if not any(doctor in (value for _, value in _identifiers(p)) for p in _of(resources, "Practitioner")):
        problems.append("The doctor who refers is not there with the NPI of the order.")
    plans = [(row[4], row[36]) for row in xdm.rows(message, "IN1")]
    held = [((next((o.get("name") for o in organizations if o.get("name") == payer), None)), member) for payer, member in plans
            if any(c.get("subscriberId") == member for c in _of(resources, "Coverage"))]
    if held != plans or len(_of(resources, "Coverage")) != len(plans):
        problems.append(f"The {len(plans)} insurances of the order are not all there, with their payer and member number.")
    return problems


def compare_with_note(note: bytes, resources: list[dict[str, Any]]) -> list[str]:
    """What the clinician wrote and the stored FHIR does not say in the same words; and codes that the clinician did not send."""
    problems: list[str] = []
    attached = _attached(resources)
    if note not in attached and xdm.letter_in(note) not in attached:
        problems.append("The clinician's note is not attached as it was sent.")
    written = note.decode("utf-8")
    listed = {"Problems": ("Condition", "code"), "Medications": ("MedicationRequest", "medicationCodeableConcept"), "Allergies": ("AllergyIntolerance", "code")}
    for title, (kind, element) in listed.items():
        concepts = [r.get(element) or {} for r in _of(resources, kind)]
        words = [c.get("text") for c in concepts]
        for item in xdm.items_of(note, title):
            if item not in words and item.rstrip(".") not in words:
                problems.append(f"{title}: '{item}' is not there in the clinician's words.")
        if kind != "AllergyIntolerance":
            for code in (c.get("code") for concept in concepts for c in concept.get("coding", [])):
                if f'code="{code}"' not in written:
                    problems.append(f"{kind}: the code {code} is not in the note. The bridge must not add codes.")
    return problems


def _arrives(form: str):
    def run(ctx: Context) -> Outcome:
        problems: list[str] = []
        if not _ready(ctx, problems):
            return Outcome(None, problems)
        number, folder = new_number(), FORMS[form]
        data = package(folder, number)
        ex = _send(ctx, data)
        if not _ok(ex, problems):
            return Outcome(ex, problems)
        ctx.state.setdefault("bridge_sent", {})[form] = number
        ctx.state.setdefault("bridge_answers", {})[form] = (ex, data)
        held = _held(ctx, number)
        if not held:
            return Outcome(ex, [NOTHING_THERE])
        problems += compare_with_order(_published(folder), held, number)
        (note,) = xdm.read(data).documents.values()
        problems += compare_with_note(note, held)
        return Outcome(ex, problems, f"Referral number of this run: {number}")
    return run


for _step, _form in zip(("K03", "K04", "K05", "K06", "K07"), FORMS):
    check(_step)(_arrives(_form))


@check("K08")
def not_carried(ctx: Context) -> Outcome:
    problems: list[str] = []
    ex = None
    for form in FORMS:
        if _referral(ctx, form, problems) is None:
            continue
        ex, data = ctx.state["bridge_answers"][form]
        notes = " ".join(str(n) for n in _object(ex).get("loss_notes") or [])
        if not notes:
            problems.append(f"{form}: the answer has no notes (loss_notes) on what could not be carried over.")
        elif form == "text":
            (note,) = xdm.read(data).documents.values()
            for item in xdm.items_of(note, "Problems") + xdm.items_of(note, "Medications"):
                if item not in notes:
                    problems.append(f"{form}: the answer does not say that '{item}' came without a code.")
        elif form != "coded" and "Not standard 360X" not in notes:
            problems.append(f"{form}: the answer does not say that this form is not standard 360X, so nothing in it is coded.")
        elif form == "PDF in a C-CDA" and "did not read its text" not in notes:
            problems.append(f"{form}: the answer does not say that nobody read the PDF.")
    return Outcome(ex, problems)


@check("K09")
def sent_twice(ctx: Context) -> Outcome:
    problems: list[str] = []
    number = _referral(ctx, "coded", problems)
    if number is None:
        return Outcome(None, problems)
    before = _held(ctx, number)
    ex = _send(ctx, ctx.state["bridge_answers"]["coded"][1])
    if _ok(ex, problems):
        if _object(ex).get("action") != "already_received":
            problems.append("The answer does not say that this referral was received before (action: already_received).")
        if not before or _held(ctx, number) != before:
            problems.append("The second time changed what the bridge holds.")
    return Outcome(ex, problems)


# ---- the dentist's answers --------------------------------------------------------------------------------

def compare_answer(answer: dict[str, Any], folder: str, number: str) -> tuple[list[str], xdm.Package | None]:
    """The package that the bridge made against the published message: event, order status, patient, number, receiver."""
    packed = answer.get("packaged")
    try:
        got = xdm.read(base64.b64decode(packed["content"]))
    except (KeyError, TypeError, ValueError):
        return [f"The answer holds no 360X package. It says: {answer.get('event')}."], None
    except xdm.PackageError as e:
        return [f"The package for the doctor can not be used: {e}."], None
    want, problems = _published(folder), []
    compared = [("event", "MSH", 9, None), ("receiver", "MSH", 6, None), ("patient number", "PID", 3, None), ("patient name", "PID", 5, None),
                ("date of birth", "PID", 7, None), ("sex", "PID", 8, None), ("order", "ORC", 1, None), ("order status", "ORC", 5, None)]
    for what, segment, at, part in compared:
        if xdm.field(got.message, segment, at, part) != xdm.field(want, segment, at, part):
            problems.append(f"The {what} is '{xdm.field(got.message, segment, at, part)}', and in the published message '{xdm.field(want, segment, at, part)}'.")
    segment, at = ("SCH", 26) if xdm.rows(want, "SCH") else ("ORC", 2)
    if xdm.field(got.message, segment, at) != xdm.field(want, segment, at).replace(NUMBER, number):
        problems.append("The referral number, or who gave it, is not the one of the referral.")
    receiver, oid = xdm.field(want, "MSH", 6, 1), xdm.field(want, "MSH", 6, 2)
    if receiver not in got.recipient or oid not in got.recipient:
        problems.append(f"The package is not addressed to {receiver}.")
    if not got.referral.startswith(number + "^"):
        problems.append("The index of the package does not have the referral number.")
    return problems, got


def _words(r: dict[str, Any]) -> list[str]:
    found = [(r.get(e) or {}).get("text") for e in ("code", "valueCodeableConcept")] + [r.get("valueString"), r.get("conclusion")]
    return [re.sub(r"\s+", " ", w).strip() for w in found if w]


def _answer(ctx: Context, folder: str, event: str, path: str, make, results: list[dict[str, Any]] | None = None) -> Outcome:
    problems: list[str] = []
    number = _referral(ctx, "coded", problems)
    if number is None:
        return Outcome(None, problems)
    ex = _tell(ctx, path, make(number))
    if not _ok(ex, problems):
        return Outcome(ex, problems)
    if _object(ex).get("event") != event:
        problems.append(f"The bridge says that it sends '{_object(ex).get('event')}', not '{event}'.")
    more, got = compare_answer(_object(ex), folder, number)
    problems += more
    if got and xdm.rows(_published(folder), "SCH") and xdm.field(got.message, "TQ1", 7) != xdm.field(_published(folder), "TQ1", 7):
        problems.append("The date and time of the visit are not the ones of the published message.")
    if got and results is not None:
        shown = " ".join(xdm.text_of(d) for d in got.documents.values() if b"<ClinicalDocument" in d)
        if not shown:
            problems.append("The result has no Consultation Note.")
        for word in (w for r in results for w in _words(r)) if shown else ():
            if word not in shown:
                problems.append(f"The doctor can not read this in the note: '{word}'")
    return Outcome(ex, problems)


@check("K10")
def accepted(ctx: Context) -> Outcome:
    return _answer(ctx, "04-accept", "accept", "/ode/task-event",
                   lambda n: {"task": task(n, "interaction-02/task-oral-evaluation-referral-accepted.json")})


@check("K11")
def booked(ctx: Context) -> Outcome:
    # The records have no Appointment: the date and time come from the published message
    start = datetime.strptime(xdm.field(_published("05-appointment-booked"), "TQ1", 7), "%Y%m%d%H%M%S%z").isoformat()
    who = _records(2)[f"PractitionerRole/{DENTIST}"].get("practitioner", {}).get("display")
    return _answer(ctx, "05-appointment-booked", "appointment-booked", "/ode/appointment-event",
                   lambda n: {"referral_id": n, "event": "booked", "appointment_start": start, "provider": who})


def _result(ctx: Context, folder: str, event: str, interaction: int, file: str, **more: Any) -> Outcome:
    results = dentists_records(interaction)
    patient = _records(interaction)["Patient/patient-angela-brooks"]
    return _answer(ctx, folder, event, "/ode/task-event",
                   lambda n: {"task": task(n, file), "patient": patient, "result_resources": results, **more}, results)


@check("K12")
def interim(ctx: Context) -> Outcome:
    return _result(ctx, "06-interim-result", "interim", 5, "interaction-06/task-oral-evaluation-referral-in-progress.json", interim=True)


@check("K13")
def outcome(ctx: Context) -> Outcome:
    return _result(ctx, "07-outcome", "outcome", 6, "interaction-06/task-oral-evaluation-referral-completed.json")


# ---- a cancellation, and what must be refused ------------------------------------------------------------------

def _is_cancellation(r: dict[str, Any]) -> bool:
    return r.get("resourceType") == "Task" and any(c.get("code") == "abort" for c in (r.get("code") or {}).get("coding", []))


@check("K14")
def another_patient(ctx: Context) -> Outcome:
    problems: list[str] = []
    number = _referral(ctx, "text", problems)
    if number is None:
        return Outcome(None, problems)

    def about_another(message: str) -> str:
        for at, value in ((3, "TEST-0000001"), (5, "Test^Another")):
            was = xdm.field(message, "PID", at, 1) if at == 3 else "^".join(xdm.field(message, "PID", at).split("^")[:2])
            message = message.replace(was, value)
        return message
    before = _held(ctx, number)
    ex = _send(ctx, xdm.with_message(package("08f-cancel-request", number), about_another))
    if ex.status != 422:
        problems.append(f"A message about another patient, under the number of this referral: expected HTTP 422, got {ex.status}.")
    if not before or _held(ctx, number) != before:
        problems.append("The message about another patient changed what the bridge holds.")
    return Outcome(ex, problems)


@check("K15")
def cancellation(ctx: Context) -> Outcome:
    problems: list[str] = []
    number = _referral(ctx, "text", problems)
    if number is None:
        return Outcome(None, problems)
    ex = _send(ctx, package("08f-cancel-request", number))
    if not _ok(ex, problems):
        return Outcome(ex, problems)
    held = _held(ctx, number) or []
    asked = [r for r in held if _is_cancellation(r)]
    if len(asked) != 1:
        return Outcome(ex, problems + [f"Expected one Task that asks to cancel (code: abort), found {len(asked)}."])
    if asked[0].get("status") != "requested":
        problems.append(f"The request to cancel is '{asked[0].get('status')}'. The dentist has not answered yet, so it is requested.")
    reason = xdm.field(_published("08f-cancel-request"), "ORC", 16, 2)
    if (asked[0].get("statusReason") or {}).get("text") != reason:
        problems.append(f"The reason '{reason}' is not there in the practice's words.")
    if (NUMBER_SYSTEM, number) not in _identifiers(asked[0]):
        problems.append("The request to cancel does not have the referral number.")
    for r in _of(held, "Task") + _of(held, "ServiceRequest"):
        if r.get("status") in ("cancelled", "revoked"):
            problems.append("The referral was cancelled at once. The practice only asked: the dentist decides.")
    return Outcome(ex, problems)


@check("K16")
def damaged(ctx: Context) -> Outcome:
    problems: list[str] = []
    if not _ready(ctx, problems):
        return Outcome(None, problems)
    number = new_number()
    whole = package(FORMS["coded"], number)
    files = xdm.files_of(whole)
    note = next(n for n in files if n.endswith("DOC00002.XML"))
    files[note] = files[note].replace(b"Clopidogrel", b"Clopidogrex")      # the index still has the hash of the real note
    ex = None
    for data, words in ((whole[:len(whole) // 2], "cut in half"), (xdm.zip_of(files), "with a note that was changed on the way")):
        ex = _send(ctx, data)
        if ex.status != 422:
            problems.append(f"A package {words}: expected HTTP 422, got {ex.status}.")
    _nothing_held(ctx, number, problems)
    return Outcome(ex, problems)
