"""hie-referral checks: a pediatrician refers a child to a dentist through the health information exchange (UC03 interaction 1).

This case plays the medical sender. It posts the published UC03 referral Bundle to the server's HIE seat and checks that
the exchange delivered it unchanged, kept a custody record, and refuses what it cannot route.

The case WRITES: it stores the UC03 sample referral on the server. The Bundle is the published one, so the same records
are written with the same content each time; nothing of anyone else's is changed. Use it only on a test server.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from pathlib import Path
from typing import Any

from ..exchange import Exchange
from ..runner import Context, Outcome, check
from .baseline import _status

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
HUB = "/hie/connie/fhir"
ROUTES = "/ode/hie/routes"
SENDER = "Organization/org-nemg"
RECIPIENT = "Organization/org-cornell-scott"
REFERRAL_ID = "REF-2026-UC03-001"
CHILD = "Timothy"
DATA = Path(__file__).resolve().parent.parent / "data" / "uc03" / "interaction-01-bundle.json"
FHIR = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"}


def referral_bundle() -> dict[str, Any]:
    """The published UC03 interaction-1 Bundle, as a real medical sender would post it."""
    return json.loads(DATA.read_text(encoding="utf-8"))


def unroutable(bundle: dict[str, Any], suffix: str) -> dict[str, Any]:
    """The same referral, addressed to an organization nobody plays (new, random ids: nothing existing is touched)."""
    b = copy.deepcopy(bundle)
    org = {"resourceType": "Organization", "id": f"harness-nowhere-{suffix}", "name": "Harness Unregistered Clinic (synthetic)"}
    role = {"resourceType": "PractitionerRole", "id": f"harness-nowhere-role-{suffix}", "organization": {"reference": f"Organization/{org['id']}"}}
    for r in (org, role):
        b["entry"].append({"fullUrl": f"urn:uuid:{uuid.uuid4()}", "resource": r, "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}})
    for e in b["entry"]:
        if e["resource"]["resourceType"] == "ServiceRequest":
            e["resource"]["performer"] = [{"reference": f"PractitionerRole/{role['id']}"}]
    return b


def without_referral(bundle: dict[str, Any]) -> dict[str, Any]:
    b = copy.deepcopy(bundle)
    b["entry"] = [e for e in b["entry"] if e["resource"]["resourceType"] in ("Patient", "Organization")]
    return b


def _post(ctx: Context, bundle: dict[str, Any], *, auth: bool = True) -> tuple[Exchange, str]:
    body = json.dumps(bundle, indent=1)
    return ctx.call("POST", HUB, auth=auth, headers=FHIR, body=body), body


def _sent(ctx: Context, problems: list[str]) -> dict[str, Any] | None:
    """Posts the referral once per run and remembers the route id and the exact bytes sent."""
    if "hie_sent" not in ctx.state:
        ex, body = _post(ctx, referral_bundle())
        route = ex.header("X-Route-Id") or ""
        ctx.state["hie_sent"] = {"exchange": ex, "body": body, "route": route if UUID.match(route) else None}
    sent = ctx.state["hie_sent"]
    if sent["route"] is None or sent["exchange"].status != 200:
        problems.append("The exchange did not accept the referral with a route id (see step H01), so this step cannot be checked.")
        return None
    return sent


def _routes(ctx: Context, problems: list[str]) -> tuple[Exchange, list[dict[str, Any]] | None]:
    ex = ctx.call("GET", ROUTES + "?limit=200", auth=True, headers={"Accept": "application/json"})
    if not _status(ex, 200, problems):
        return ex, None
    body = ex.json()
    if not isinstance(body, list) or not all(isinstance(r, dict) for r in body):
        problems.append("The custody log should be a JSON list of routes.")
        return ex, None
    return ex, body


def _route(ctx: Context, problems: list[str]) -> tuple[Exchange | None, dict[str, Any] | None]:
    sent = _sent(ctx, problems)
    if sent is None:
        return None, None
    ex, rows = _routes(ctx, problems)
    if rows is None:
        return ex, None
    mine = [r for r in rows if r.get("id") == sent["route"]]
    if not mine:
        problems.append("The route id the exchange returned is not in its custody log.")
        return ex, None
    return ex, mine[0]


def _outcome(ex: Exchange, problems: list[str]) -> None:
    body = ex.json()
    if not isinstance(body, dict) or body.get("resourceType") != "OperationOutcome" or not body.get("issue"):
        problems.append("A refusal should be a FHIR OperationOutcome that says why.")


@check("H01")
def exchange_accepts_and_delivers(ctx: Context) -> Outcome:
    problems: list[str] = []
    ctx.state.pop("hie_sent", None)
    _sent(ctx, [])
    ex: Exchange = ctx.state["hie_sent"]["exchange"]
    if _status(ex, 200, problems):
        body = ex.json()
        if not isinstance(body, dict) or body.get("resourceType") != "Bundle" or body.get("type") != "transaction-response":
            problems.append("A delivered referral should be answered with a Bundle of type transaction-response.")
        if ctx.state["hie_sent"]["route"] is None:
            problems.append("The reply carries no usable X-Route-Id header.")
    return Outcome(ex, problems, note="referral id " + REFERRAL_ID)


@check("H02")
def custody_record_names_the_parties(ctx: Context) -> Outcome:
    problems: list[str] = []
    ex, route = _route(ctx, problems)
    if route is not None:
        for name, want in (("outcome", "delivered"), ("sender", SENDER), ("recipient", RECIPIENT), ("referralId", REFERRAL_ID), ("kind", "referral")):
            if route.get(name) != want:
                problems.append(f"{name} should be {want!r}, got {route.get(name)!r}.")
        if not route.get("hub"):
            problems.append("The record does not name the exchange (hub).")
        if not route.get("receivedAt") or not route.get("forwardedAt"):
            problems.append("The record should say when the exchange received the referral and when it passed it on.")
        elif str(route["forwardedAt"]) < str(route["receivedAt"]):
            problems.append("The record says the referral was passed on before it was received.")
        if not UUID.match(str(route.get("receiptId") or "")):
            problems.append("A referral delivered to this server's own receiver should name the receipt it became.")
    return Outcome(ex, problems)


@check("H03")
def receiver_got_exactly_what_was_sent(ctx: Context) -> Outcome:
    problems: list[str] = []
    ex, route = _route(ctx, problems)
    rid = str((route or {}).get("receiptId") or "")
    if route is None or not UUID.match(rid):
        if route is not None:
            problems.append("The route names no receipt (see step H02), so this step cannot be checked.")
        return Outcome(ex, problems)
    receipt = ctx.call("GET", f"/ode/receipts/{rid}", auth=True, headers={"Accept": "application/json"})
    if _status(receipt, 200, problems):
        body = receipt.json()
        if not isinstance(body, dict) or body.get("useCase") != "uc03":
            problems.append("The receipt should be a UC03 receipt.")
    payload = ctx.call("GET", f"/ode/receipts/{rid}/payload", auth=True, headers={"Accept": "application/fhir+json"})
    if _status(payload, 200, problems) and payload.response_body != ctx.state["hie_sent"]["body"].encode("utf-8"):
        problems.append("What the receiver holds differs from the bytes that were sent: the exchange changed the referral.")
    return Outcome(payload, problems)


@check("H04")
def unroutable_referral_is_refused(ctx: Context) -> Outcome:
    problems: list[str] = []
    suffix = uuid.uuid4().hex[:12]
    ex, _ = _post(ctx, unroutable(referral_bundle(), suffix))
    if ex.status != 422:
        problems.append(f"A referral for an organization nobody plays answered HTTP {ex.status}; it must be 422.")
    else:
        _outcome(ex, problems)
    _, rows = _routes(ctx, problems)
    if rows is not None:
        mine = [r for r in rows if r.get("recipient") == f"Organization/harness-nowhere-{suffix}"]
        if not mine:
            problems.append("The refused referral is not in the custody log.")
        elif mine[0].get("outcome") != "no-route" or mine[0].get("receiptId"):
            problems.append(f"The log should record outcome 'no-route' and no receipt, got {mine[0].get('outcome')!r} and receipt {mine[0].get('receiptId')!r}.")
    return Outcome(ex, problems)


@check("H05")
def bundle_without_a_referral_is_refused(ctx: Context) -> Outcome:
    problems: list[str] = []
    ex, _ = _post(ctx, without_referral(referral_bundle()))
    if ex.status != 422:
        problems.append(f"A Bundle with no ServiceRequest answered HTTP {ex.status}; it must be 422.")
    else:
        _outcome(ex, problems)
    return Outcome(ex, problems)


@check("H06")
def exchange_and_log_need_the_token(ctx: Context) -> Outcome:
    problems: list[str] = []
    post, _ = _post(ctx, referral_bundle(), auth=False)
    if post.status != 401:
        problems.append(f"The exchange answered HTTP {post.status} without a token; it must be 401.")
    log = ctx.call("GET", ROUTES, headers={"Accept": "application/json"})
    if log.status != 401:
        problems.append(f"The custody log answered HTTP {log.status} without a token; it must be 401.")
    for ex in (post, log):
        if CHILD.encode("utf-8") in ex.response_body:
            problems.append("A reply without a token contains the child's name.")
    return Outcome(post, problems)


@check("H07")
def servers_own_tests_agree(ctx: Context) -> Outcome:
    problems: list[str] = []
    ex, route = _route(ctx, problems)
    rid = str((route or {}).get("receiptId") or "")
    if route is None or not UUID.match(rid):
        if route is not None:
            problems.append("The route names no receipt (see step H02), so this step cannot be checked.")
        return Outcome(ex, problems)
    run = ctx.call("GET", f"/ode/tests/receiving/{rid}", auth=True, headers={"Accept": "application/json"})
    if _status(run, 200, problems):
        body = run.json()
        tests = {t.get("id"): t.get("result") for g in (body.get("groups") or []) for t in (g.get("tests") or [])} if isinstance(body, dict) else {}
        for wanted in ("RCV-6.1", "RCV-6.2"):
            if tests.get(wanted) != "pass":
                problems.append(f"{wanted} should be 'pass', got {tests.get(wanted)!r}.")
        bad = sorted(k for k, v in tests.items() if v == "fail")
        if bad:
            problems.append("The server's own tests report failures: " + ", ".join(str(b) for b in bad) + ".")
    return Outcome(run, problems)
