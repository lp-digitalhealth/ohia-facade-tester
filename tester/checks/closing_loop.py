"""closing-loop checks: a referral goes out, and the treating practice sends the result back.

This case plays BOTH practices, because the test server does not act as the treating practice over the wire: it sends
a referral as the referring practice, then the result as the treating practice, and then checks what the server says
about that result and what it now holds.

The case WRITES: it stores a few clearly-labelled test resources on the server (every id and the referral id carry a
random suffix, so it never overwrites anyone's sample) and leaves receipts there. Use it only on a test server.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from ..exchange import Exchange
from ..runner import Context, Outcome, check
from .baseline import _status

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
REFERRAL_ID_SYSTEM = "urn:ohia:referral-id"
SUB_STATUS = "http://ohia-codes.org/CodeSystem/ode-referral-sub-status"
CLOSING = "RCV-5"
FHIR = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"}


def referral_id(suffix: str) -> str:
    return f"REF-LOOP-{suffix}"


def ids(suffix: str) -> dict[str, str]:
    return {k: f"harness-loop-{k}-{suffix}" for k in
            ("patient", "from-org", "to-org", "from-dentist", "to-dentist", "referral", "task", "procedure", "summary", "note")}


def _ref(kind: str, i: dict[str, str], key: str) -> dict[str, str]:
    return {"reference": f"{kind}/{i[key]}"}


def _bundle(resources: list[dict[str, Any]]) -> dict[str, Any]:
    return {"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, r['resourceType'] + '/' + r['id'])}", "resource": r,
         "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}} for r in resources]}


def _people(i: dict[str, str]) -> list[dict[str, Any]]:
    return [
        {"resourceType": "Patient", "id": i["patient"], "name": [{"text": "Harness Loop-Patient"}]},
        {"resourceType": "Organization", "id": i["from-org"], "name": "Harness Referring Practice (synthetic)"},
        {"resourceType": "Organization", "id": i["to-org"], "name": "Harness Treating Practice (synthetic)"},
        {"resourceType": "Practitioner", "id": i["from-dentist"], "name": [{"text": "Harness Referring Dentist"}]},
        {"resourceType": "Practitioner", "id": i["to-dentist"], "name": [{"text": "Harness Treating Dentist"}]},
    ]


def _service_request(i: dict[str, str], suffix: str) -> dict[str, Any]:
    return {"resourceType": "ServiceRequest", "id": i["referral"], "status": "active", "intent": "order",
            "identifier": [{"system": REFERRAL_ID_SYSTEM, "value": referral_id(suffix)}],
            "code": {"text": "Restorative treatment (test harness)"}, "subject": _ref("Patient", i, "patient"),
            "requester": _ref("Organization", i, "from-org"), "performer": [_ref("Organization", i, "to-org")]}


def _task(i: dict[str, str], suffix: str, status: str) -> dict[str, Any]:
    return {"resourceType": "Task", "id": i["task"], "status": status, "intent": "order",
            "identifier": [{"system": REFERRAL_ID_SYSTEM, "value": referral_id(suffix)}],
            "focus": _ref("ServiceRequest", i, "referral"), "for": _ref("Patient", i, "patient"),
            "requester": _ref("Organization", i, "from-org"), "owner": _ref("Organization", i, "to-org")}


def build_referral(suffix: str) -> dict[str, Any]:
    """What the referring practice sends: an active referral and its Task, waiting for the treating practice."""
    i = ids(suffix)
    return _bundle(_people(i) + [_service_request(i, suffix), _task(i, suffix, "requested")])


def build_result(suffix: str, *, referral_status: str = "active", note_as_result: bool = False,
                 outputs: bool = True) -> dict[str, Any]:
    """What the treating practice sends back. The keyword arguments break one rule each, for the steps that need it."""
    i = ids(suffix)
    referral = _service_request(i, suffix)
    referral["status"] = referral_status
    procedure = {"resourceType": "Procedure", "id": i["procedure"], "status": "completed", "code": {"text": "Restoration placed"},
                 "subject": _ref("Patient", i, "patient"), "basedOn": [_ref("ServiceRequest", i, "referral")]}
    summary = {"resourceType": "ClinicalImpression", "id": i["summary"], "status": "completed",
               "subject": _ref("Patient", i, "patient"), "summary": "Treatment completed without complication (test harness)."}
    note = {"resourceType": "Communication", "id": i["note"], "status": "completed", "subject": _ref("Patient", i, "patient"),
            "sender": _ref("Practitioner", i, "to-dentist"), "recipient": [_ref("Practitioner", i, "from-dentist")],
            "payload": [{"contentString": "Thank you for the referral (test harness)."}]}
    task = _task(i, suffix, "completed")
    task["businessStatus"] = {"coding": [{"system": SUB_STATUS, "code": "outcome-final"}]}
    listed = [("Procedure performed", _ref("Procedure", i, "procedure")),
              ("Treatment summary", _ref("ClinicalImpression", i, "summary"))]
    if note_as_result:
        listed.append(("Note", _ref("Communication", i, "note")))
    if outputs:
        task["output"] = [{"type": {"text": t}, "valueReference": r} for t, r in listed]
    return _bundle(_people(i) + [referral, task, procedure, summary, note])


def _post(ctx: Context, bundle: dict[str, Any]) -> Exchange:
    return ctx.call("POST", "/ode/receive/uc07", auth=True, headers=FHIR, body=json.dumps(bundle, indent=1))


def _receipt(ex: Exchange) -> str | None:
    rid = ex.header("X-Receipt-Id") or ""
    return rid if UUID.match(rid) else None


def _accepted(ex: Exchange, problems: list[str]) -> str | None:
    if not _status(ex, 200, problems):
        return None
    body = ex.json()
    if not isinstance(body, dict) or body.get("resourceType") != "Bundle" or body.get("type") != "transaction-response":
        problems.append("A posted transaction should be answered with a Bundle of type transaction-response.")
    rid = _receipt(ex)
    if rid is None:
        problems.append("The reply carries no usable X-Receipt-Id header.")
    return rid


def _suffix(ctx: Context) -> str:
    return ctx.state.setdefault("loop_suffix", uuid.uuid4().hex[:12])


def _sent(ctx: Context, key: str, build, problems: list[str], needs: str) -> str | None:
    """The receipt id of a message sent once per run, or None with a problem naming the step that should have sent it."""
    if key not in ctx.state:
        ex = _post(ctx, build())
        ctx.state[key] = (ex, _receipt(ex) if ex.status == 200 else None)
    rid = ctx.state[key][1]
    if rid is None:
        problems.append(f"The message was not accepted with a receipt id (see step {needs}), so this step cannot be checked.")
    return rid


def _referral_receipt(ctx: Context, problems: list[str]) -> str | None:
    return _sent(ctx, "loop_referral", lambda: build_referral(_suffix(ctx)), problems, "L01")


def _result_receipt(ctx: Context, problems: list[str]) -> str | None:
    if _referral_receipt(ctx, problems) is None:
        return None
    return _sent(ctx, "loop_result", lambda: build_result(_suffix(ctx)), problems, "L03")


def _tests(ctx: Context, rid: str, problems: list[str]) -> tuple[Exchange, dict[str, str] | None]:
    """The server's closing-the-loop results for one receipt: test id to result. Empty if the group is absent."""
    ex = ctx.call("GET", f"/ode/tests/receiving/{rid}", auth=True, headers={"Accept": "application/json"})
    if not _status(ex, 200, problems):
        return ex, None
    body = ex.json()
    groups = body.get("groups") if isinstance(body, dict) else None
    if not isinstance(groups, list):
        problems.append("The answer should be a JSON object with a list of test groups.")
        return ex, None
    return ex, {t.get("id"): t.get("result") for g in groups if g.get("id") == CLOSING for t in g.get("tests", [])}


@check("L01")
def referral_is_accepted(ctx: Context) -> Outcome:
    problems: list[str] = []
    ctx.state.pop("loop_referral", None)
    ctx.state.pop("loop_result", None)
    ex = _post(ctx, build_referral(_suffix(ctx)))
    ctx.state["loop_referral"] = (ex, _accepted(ex, problems))
    return Outcome(ex, problems, note="referral id " + referral_id(_suffix(ctx)))


@check("L02")
def open_referral_is_not_reported_as_closed(ctx: Context) -> Outcome:
    problems: list[str] = []
    rid = _referral_receipt(ctx, problems)
    if rid is None:
        return Outcome(problems=problems)
    ex, results = _tests(ctx, rid, problems)
    if results:
        problems.append("The referral is still open, but the server judged it on closing the loop.")
    return Outcome(ex, problems)


@check("L03")
def result_is_accepted(ctx: Context) -> Outcome:
    problems: list[str] = []
    if _referral_receipt(ctx, problems) is None:
        return Outcome(problems=problems)
    ex = _post(ctx, build_result(_suffix(ctx)))
    ctx.state["loop_result"] = (ex, _accepted(ex, problems))
    return Outcome(ex, problems)


@check("L04")
def result_passes_every_closing_test(ctx: Context) -> Outcome:
    problems: list[str] = []
    rid = _result_receipt(ctx, problems)
    if rid is None:
        return Outcome(problems=problems)
    ex, results = _tests(ctx, rid, problems)
    if results is not None:
        for n in range(1, 7):
            got = results.get(f"{CLOSING}.{n}")
            if got != "pass":
                problems.append(f"{CLOSING}.{n} should pass for a complete result, got {got!r}.")
    return Outcome(ex, problems)


@check("L05")
def server_holds_an_active_referral_and_a_completed_task(ctx: Context) -> Outcome:
    problems: list[str] = []
    if _result_receipt(ctx, problems) is None:
        return Outcome(problems=problems)
    i = ids(_suffix(ctx))
    ex = None
    for path, want in ((f"/fhir/ServiceRequest/{i['referral']}", "active"), (f"/fhir/Task/{i['task']}", "completed")):
        ex = ctx.call("GET", path, auth=True, headers={"Accept": "application/fhir+json"})
        if not _status(ex, 200, problems):
            break
        body = ex.json()
        got = body.get("status") if isinstance(body, dict) else None
        if got != want:
            problems.append(f"{path} should have status {want!r}, got {got!r}.")
            break
    return Outcome(ex, problems)


def _broken_result(ctx: Context, test_id: str, why: str, *, may_refuse: bool = False, **change: Any) -> Outcome:
    """Sends a result that breaks one rule. The server must say so in that test (or, where allowed, refuse it)."""
    problems: list[str] = []
    ex = _post(ctx, build_result(uuid.uuid4().hex[:12], **change))
    if may_refuse and ex.status in (400, 422):
        body = ex.json()
        if not isinstance(body, dict) or body.get("resourceType") != "OperationOutcome":
            problems.append("A refusal should say why in an OperationOutcome.")
        return Outcome(ex, problems, note="refused")
    rid = _accepted(ex, problems)
    if rid is None:
        return Outcome(ex, problems)
    ex, results = _tests(ctx, rid, problems)
    if results is not None and results.get(test_id) != "fail":
        problems.append(f"{why} {test_id} should fail, got {results.get(test_id)!r}.")
    return Outcome(ex, problems, note="accepted and reported" if may_refuse else "")


@check("L06")
def changed_referral_does_not_pass_unnoticed(ctx: Context) -> Outcome:
    return _broken_result(ctx, f"{CLOSING}.6", "The treating practice marked the referral completed.",
                          may_refuse=True, referral_status="completed")


@check("L07")
def courtesy_note_listed_as_a_result_is_reported(ctx: Context) -> Outcome:
    return _broken_result(ctx, f"{CLOSING}.5", "A note between clinicians was listed as a result.", note_as_result=True)


@check("L08")
def result_without_a_list_of_results_is_reported(ctx: Context) -> Outcome:
    return _broken_result(ctx, f"{CLOSING}.4", "The Task listed no results.", outputs=False)


@check("L09")
def test_results_need_the_token(ctx: Context) -> Outcome:
    problems: list[str] = []
    rid = _result_receipt(ctx, problems)
    if rid is None:
        return Outcome(problems=problems)
    ex = ctx.call("GET", f"/ode/tests/receiving/{rid}", headers={"Accept": "application/json"})
    if ex.status != 401:
        problems.append(f"The test results answered HTTP {ex.status} without a token; it must be 401.")
    return Outcome(ex, problems)
