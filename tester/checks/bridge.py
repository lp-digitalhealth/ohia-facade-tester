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
from datetime import datetime, timedelta, timezone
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
    ex = ctx.state["bridge_inbox"] = _call(ctx, "GET", f"/episodes/{number}/inbox")
    resources = _object(ex).get("resources")
    return resources if ex.status == 200 and isinstance(resources, list) else None


def _nothing_held(ctx: Context, number: str, problems: list[str]) -> None:
    held = _held(ctx, number)
    if held is None:
        status = ctx.state["bridge_inbox"].status
        problems.append("BRIDGE_TOKEN is not the token of this bridge (HTTP 401)." if status == 401 else
                        f"The bridge does not say what it holds for the refused referral (HTTP {status}), so this can not be checked.")
    elif held:
        problems.append(f"The bridge refused the message, but holds {len(held)} records of it.")


def _unchanged(ctx: Context, number: str, before: list[dict[str, Any]] | None, problems: list[str], what: str) -> None:
    if not before:
        problems.append(NOTHING_THERE)
    elif _held(ctx, number) != before:
        problems.append(f"{what} changed what the bridge holds.")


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


Address = dict[str, dict[str, Any]]
# What a referral with problems, medicines, allergies, insurance and a note can become
KINDS = {"Patient", "Organization", "Practitioner", "PractitionerRole", "Coverage", "DocumentReference", "Binary", "ServiceRequest", "Task", "Provenance",
         "Condition", "MedicationRequest", "AllergyIntolerance", "List"}
# What the notes of UC08 do not say about any medicine or allergy
NOT_SAID = ("doNotPerform", "dosageInstruction", "criticality", "reaction")


def _references(what: Any) -> list[dict[str, Any]]:
    if isinstance(what, list):
        return [r for x in what for r in _references(x)]
    if not isinstance(what, dict):
        return []
    return ([what] if isinstance(what.get("reference"), str) else []) + [r for x in what.values() for r in _references(x)]


def addresses(resources: list[dict[str, Any]], answer: dict[str, Any]) -> Address:
    """How the resources call each other. On a FHIR server: type and id. In a file: the name that the bridge's answer gives."""
    named = [(e.get("fullUrl"), e.get("resource")) for e in (answer.get("bundle") or {}).get("entry", [])]
    found = {}
    for r in resources:
        name = f"{r.get('resourceType')}/{r['id']}" if r.get("id") else next((n for n, there in named if n and there == r and n not in found), None)
        if name:
            found[name] = r
    return found


def _named(where: Address, reference: Any) -> dict[str, Any]:
    return where.get((reference or {}).get("reference", ""), {}) if isinstance(reference, dict) else {}


def _practice(where: Address, reference: Any) -> dict[str, Any]:
    """The organization behind a requester, performer or owner."""
    found = _named(where, reference)
    return _named(where, found.get("organization")) if found.get("resourceType") == "PractitionerRole" else found


def _is(organization: dict[str, Any], message: str, number_of_field: int) -> bool:
    title, oid = xdm.field(message, "MSH", number_of_field, 1), xdm.field(message, "MSH", number_of_field, 2)
    return organization.get("name") == title and any(value in (oid, f"urn:oid:{oid}") for _, value in _identifiers(organization))


def compare_with_order(message: str, resources: list[dict[str, Any]], number: str, where: Address) -> list[str]:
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
    home = [xdm.field(message, "PID", 11, part) for part in (1, 3, 4, 5)]
    if home not in [[" ".join(a.get("line", [])), a.get("city"), a.get("state"), a.get("postalCode")] for a in patient.get("address", [])]:
        problems.append("The patient's address is not the one in the order.")
    phone = "".join(xdm.field(message, "PID", 13, part) for part in (6, 7))
    if not any(re.sub(r"\D", "", str(c.get("value"))).endswith(phone) for c in patient.get("telecom", [])):
        problems.append("The patient's phone number is not the one in the order.")
    chart = (f"urn:oid:{xdm.field(message, 'PID', 3, 4).split('&')[1]}", xdm.field(message, "PID", 3, 1))
    if chart not in _identifiers(patient):
        problems.append(f"The patient does not have the practice's chart number {chart[1]}.")
    for r in (request, work):
        if (NUMBER_SYSTEM, number) not in _identifiers(r):
            problems.append(f"The {r['resourceType']} does not have the referral number.")
    if work.get("status") != "requested" or request.get("status") != "active":
        problems.append(f"A new referral is an active ServiceRequest and a requested Task, not {request.get('status')} and {work.get('status')}.")
    reason = xdm.field(message, "OBR", 31, 2)
    said = [request.get("code") or {}, *request.get("reasonCode", [])]
    if reason not in [c.get("text") for c in said]:
        problems.append("The reason for the referral is not in the ServiceRequest in the doctor's own words.")
    sent = set(re.split(r"[\^&~|\r\n]", message))
    for code in (c.get("code") for concept in said for c in concept.get("coding", [])):
        if code not in sent:
            problems.append(f"ServiceRequest: the code {code} is not in the order. The bridge must not add codes.")
    if (request.get("occurrencePeriod") or {}).get("end") != _date(xdm.field(message, "TQ1", 8)):
        problems.append(f"The ServiceRequest does not say that the patient should be seen by {_date(xdm.field(message, 'TQ1', 8))}.")
    # Who is who: the resources must point to each other as the order says
    for r in resources:
        for element in ("subject", "patient", "for", "beneficiary"):
            if element in r and _named(where, r[element]) is not patient:
                problems.append(f"A {r['resourceType']} is not about the patient of the order ({element}).")
    # From the request a dentist must find all the rest: the note, the problems, the medication list
    if _named(where, work.get("focus")) is not request:
        problems.append("The Task does not point to the ServiceRequest (focus).")
    reached, todo = [request], [request]
    while todo:
        for r in (_named(where, x) for x in _references(todo.pop())):
            if r and not any(r is x for x in reached):
                reached.append(r)
                todo.append(r)
    lost = {str(r.get("resourceType")) for r in resources if r.get("resourceType") not in ("Task", "Provenance") and not any(r is x for x in reached)}
    if lost:
        problems.append(f"Nothing leads from the ServiceRequest to: {', '.join(sorted(lost))}.")
    if other := sorted({str(r.get("resourceType")) for r in resources} - KINDS):
        problems.append(f"The message has nothing that could be: {', '.join(other)}.")
    performer = (request.get("performer") or [None])[0]
    owner = [work["owner"]] if "owner" in work else []      # a Task can have none until the dentist accepts
    for number_of_field, who, there in ((4, "sends", [request.get("requester"), work.get("requester")]), (6, "receives", [performer, *owner])):
        if not all(_is(_practice(where, x), message, number_of_field) for x in there):
            problems.append(f"The practice that {who} the referral is not {xdm.field(message, 'MSH', number_of_field, 1)}, with its OID.")
    doctor = _named(where, _named(where, request.get("requester")).get("practitioner"))
    called = (doctor.get("name") or [{}])[0]
    if (xdm.field(message, "ORC", 12, 1) not in (value for _, value in _identifiers(doctor))
            or called.get("family") != xdm.field(message, "ORC", 12, 2) or xdm.field(message, "ORC", 12, 3) not in (called.get("given") or [])):
        problems.append("The doctor who refers is not the one of the order, with name and NPI.")
    plans = sorted((row[4], row[2].split("^")[1], row[36], _date(row[12]), _date(row[13])) for row in xdm.rows(message, "IN1"))
    held = sorted((str(_named(where, (c.get("payor") or [None])[0]).get("name")),
                    next((str(k.get("name")) for k in c.get("class", []) if any(t.get("code") == "plan" for t in (k.get("type") or {}).get("coding", []))), ""),
                    str(c.get("subscriberId")), str((c.get("period") or {}).get("start")), str((c.get("period") or {}).get("end"))) for c in _of(resources, "Coverage"))
    if held != plans:
        problems.append(f"The {len(plans)} insurances of the order are not all there, each with its payer, plan, member number and period.")
    return problems


NO_KNOWN = ("http://snomed.info/sct", "409137002")      # SNOMED CT: No known drug allergy. It is how FHIR says the C-CDA's "Allergy to drug", negated


def _shown(codes: set[tuple[str, str]]) -> str:
    return ", ".join(f"{system}|{code}" for system, code in sorted(codes)) or "none"


def compare_with_note(note: bytes, resources: list[dict[str, Any]]) -> list[str]:
    """What the clinician wrote and the stored FHIR does not say in the same words; and what nobody wrote."""
    problems: list[str] = []
    attached = [a for a in _attached(resources) if a in (note, xdm.letter_in(note))]
    if not attached:
        problems.append("The clinician's note is not attached as it was sent.")
    if len(attached) != len(_attached(resources)):
        problems.append("A file is attached that the practice did not send.")
    text = xdm.plain((note + b" " + (xdm.letter_in(note) or b"")).decode("utf-8", "replace"))
    for said in (n.get("text", "") for r in _of(resources, "ServiceRequest") for n in r.get("note", [])):
        for line in said.split("\n"):
            if line != "Letter" and xdm.plain(line) not in text:       # the bridge's title for a plain letter
                problems.append(f"A note of the ServiceRequest says '{line[:80]}'. Nobody wrote that.")
    if len(attached) != len(set(attached)):
        problems.append("The clinician's note is attached more than once.")
    listed = {"Problems": ("Condition", "code"), "Medications": ("MedicationRequest", "medicationCodeableConcept"), "Allergies": ("AllergyIntolerance", "code")}
    for title, (kind, element) in listed.items():
        items = {words.rstrip("."): codes for words, codes in xdm.items_of(note, title).items()}
        if kind == "AllergyIntolerance" and b'negationInd="true"' in note:
            items = {words: codes | {NO_KNOWN} for words, codes in items.items()}
        found: dict[str, int] = {}
        for r in _of(resources, kind):
            concept = r.get(element) or {}
            words = str(concept.get("text")).rstrip(".")
            found[words] = found.get(words, 0) + 1
            if words not in items:
                problems.append(f"{title}: '{words}' is not in the note. Nobody wrote that.")
                continue
            codes = {(str(c.get("system")), str(c.get("code"))) for c in concept.get("coding", [])}
            for more in (e for e in NOT_SAID if r.get(e)):
                problems.append(f"{title}: '{words}' has {more}. The note does not say that.")
            if codes != items[words]:
                problems.append(f"{title}: '{words}' has the codes {_shown(codes)}, and in the note {_shown(items[words])}.")
            told = [r.get("status")] if kind == "MedicationRequest" else [c.get("code") for s in ("clinicalStatus", "verificationStatus") for c in (r.get(s) or {}).get("coding", [])]
            if not set(told) <= {"active", "confirmed"}:
                problems.append(f"{title}: '{words}' is {', '.join(map(str, told))}. The note does not say that.")
        for words in items:
            if words not in found:
                problems.append(f"{title}: '{words}' is not there in the clinician's words.")
            elif found[words] > 1:
                problems.append(f"{title}: '{words}' is there {found[words]} times.")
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
        problems += compare_with_order(_published(folder), held, number, addresses(held, _object(ex)))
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
            for item in (*xdm.items_of(note, "Problems"), *xdm.items_of(note, "Medications")):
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
        _unchanged(ctx, number, before, problems, "The second time")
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
    compared = [("event", "MSH", 9, None), ("sender", "MSH", 4, None), ("receiver", "MSH", 6, None), ("patient number", "PID", 3, None), ("patient name", "PID", 5, None),
                ("date of birth", "PID", 7, None), ("sex", "PID", 8, None), ("order", "ORC", 1, None), ("order status", "ORC", 5, None)]
    for what, segment, at, part in compared:
        if xdm.field(got.message, segment, at, part) != xdm.field(want, segment, at, part):
            problems.append(f"The {what} is '{xdm.field(got.message, segment, at, part)}', and in the published message '{xdm.field(want, segment, at, part)}'.")
    segment, at = ("SCH", 26) if xdm.rows(want, "SCH") else ("ORC", 2)
    if xdm.field(got.message, segment, at) != xdm.field(want, segment, at).replace(NUMBER, number):
        problems.append("The referral number, or who gave it, is not the one of the referral.")
    to = xdm.read((_messages() / folder / "package.zip").read_bytes()).recipient
    if got.recipient != to:
        problems.append(f"The package is addressed to '{got.recipient}', and the published one to '{to}'.")
    chart = xdm.field(want, "PID", 3, 1)
    if not got.patients or any(p.split("^")[0] != chart for p in got.patients):
        problems.append("The index of the package is not about the patient of the referral.")
    if not got.referral.startswith(number + "^"):
        problems.append("The index of the package does not have the referral number.")
    return problems, got


def _text(concept: Any) -> str:
    return re.sub(r"\s+", " ", (concept or {}).get("text") or "").strip()


def _says(line: str, name: str, value: str) -> bool:
    """The line has the value right after the name: only signs or a date may stand between, no word such as "not"."""
    return any(re.fullmatch(r"(?:\d{4}-\d\d-\d\d(?:T[\d:.+-]+Z?)?|\W)*", line[start.end():at.start()]) for start in re.finditer(re.escape(name), line)
               for at in re.finditer(re.escape(value) + r"(?!\w)", line) if at.start() >= start.end())


def compare_note_with_records(note: bytes, message: str, records: list[dict[str, Any]]) -> list[str]:
    """What the dentist recorded and the doctor can not read; whom the note is about; and codes that the dentist did not give."""
    problems: list[str] = []
    numbers, name, born = xdm.patient_of(note)
    given, family = xdm.field(message, "PID", 5, 2), xdm.field(message, "PID", 5, 1)
    if xdm.field(message, "PID", 3, 1) not in numbers or name != f"{given} {family}" or born != xdm.field(message, "PID", 7):
        problems.append("The Consultation Note is not about the patient of the referral.")
    lines = xdm.lines_of(note)
    own = sorted({w for r in records for w in (_text(r.get("code")), r.get("valueString"), r.get("conclusion")) if w}, key=len, reverse=True)
    for r in records:
        what = _text(r.get("code"))
        mine = [line for line in lines if what in line]
        if not mine:
            problems.append(f"The doctor can not read this in the note: '{what}'")
        elif isinstance(r.get("valueBoolean"), bool):
            right, wrong = (("yes", "true"), ("no", "false")) if r["valueBoolean"] else (("no", "false"), ("yes", "true"))
            if not any(_says(line, what, w) for line in mine for w in right) or any(_says(line, what, w) for line in mine for w in wrong):
                problems.append(f"The note does not say '{what}: {right[0]}'.")
        else:
            value = re.sub(r"\s+", " ", r.get("valueString") or _text(r.get("valueCodeableConcept"))).strip()
            if value and not any(_says(line, what, value) for line in mine):
                problems.append(f"The note does not say '{what}: {value}'.")
        for line in mine:
            around = line
            for words in own:
                around = around.replace(words, " ")
            if not isinstance(r.get("valueBoolean"), bool) and re.search(r"\b(not|no|never|denied|refuted|excluded|ruled out)\b", around, re.I):
                problems.append(f"The note denies this, and the dentist did not: '{line[:120]}'")
            if any(tooth not in re.findall(r"#\d+", json.dumps(records)) for tooth in re.findall(r"#\d+", line)) or (
                    r.get("bodySite") and set(re.findall(r"#\d+", around)) - set(re.findall(r"#\d+", json.dumps(r["bodySite"])))):
                problems.append(f"The note names another tooth than the dentist: '{line[:120]}'")
        if r.get("conclusion") and not any(re.sub(r"\s+", " ", r["conclusion"]).strip() in line for line in mine):
            problems.append(f"The conclusion of '{what}' is not in the note in the dentist's words.")
        for form in r.get("presentedForm", []):
            if form.get("data") and re.sub(r"\s", "", form["data"]) not in re.sub(r"\s", "", note.decode("utf-8")):
                problems.append(f"The report '{what}' is not in the note as the dentist wrote it. (A bridge with a small ODE_ADAPTER_ATTACHMENT_EMBED_MAX_BYTES sends a link: raise it for the test.)")
    recorded = {c.get("code") for r in records for c in _codings(r)}
    for _, code in sorted(xdm.codes_in(note)):
        if code not in recorded:
            problems.append(f"The code {code} in the note is not one of the dentist's. The bridge must not add codes.")
    return problems


def _codings(what: Any) -> list[dict[str, Any]]:
    if isinstance(what, list):
        return [c for x in what for c in _codings(x)]
    if not isinstance(what, dict):
        return []
    return [c for c in what.get("coding", []) if isinstance(c, dict)] + [c for x in what.values() for c in _codings(x)]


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
        notes = [d for d in got.documents.values() if b"<ClinicalDocument" in d]
        if len(notes) != 1:
            problems.append(f"Expected one Consultation Note with the result, found {len(notes)}.")
        for note in notes:
            problems += compare_note_with_records(note, _published(folder), results)
    return Outcome(ex, problems)


@check("K10")
def accepted(ctx: Context) -> Outcome:
    return _answer(ctx, "04-accept", "accept", "/ode/task-event",
                   lambda n: {"task": task(n, "interaction-02/task-oral-evaluation-referral-accepted.json")})


@check("K11")
def booked(ctx: Context) -> Outcome:
    # The records have no Appointment: the date and time come from the published message
    # A dental system says it in local time, so the same moment is given five hours behind UTC
    start = datetime.strptime(xdm.field(_published("05-appointment-booked"), "TQ1", 7), "%Y%m%d%H%M%S%z").astimezone(timezone(timedelta(hours=-5))).isoformat()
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

    # Message and index name the same patient, so only a look at the referral shows that it is the wrong one
    message = _published("08f-cancel-request")
    another = {xdm.field(message, "PID", 3, 1): "TEST-0000001", f"{xdm.field(message, 'PID', 5, 1)}^{xdm.field(message, 'PID', 5, 2)}": "Test^Another",
               f"{xdm.field(message, 'PID', 5, 2)} {xdm.field(message, 'PID', 5, 1)}": "Another Test"}
    before = _held(ctx, number)
    ex = _send(ctx, xdm.with_words(package("08f-cancel-request", number), another))
    if ex.status != 422:
        problems.append(f"A message about another patient, under the number of this referral: expected HTTP 422, got {ex.status}.")
    _unchanged(ctx, number, before, problems, "The message about another patient")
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
    message = _published("08f-cancel-request")
    about, asks = asked[0].get("for") or {}, asked[0].get("requester") or {}
    if (asked[0].get("focus") or {}).get("reference") != f"Task/{_object(ctx.state['bridge_answers']['text'][0]).get('task_id')}":
        problems.append("The request to cancel does not point to the Task of the referral (focus).")
    if about.get("display") != f"{xdm.field(message, 'PID', 5, 2)} {xdm.field(message, 'PID', 5, 1)}" and "reference" not in about:
        problems.append("The request to cancel is not about the patient of the referral.")
    if xdm.field(message, "ORC", 12, 2) not in str(asks.get("display")) and "reference" not in asks:
        problems.append("The request to cancel does not come from the doctor who asks.")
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
