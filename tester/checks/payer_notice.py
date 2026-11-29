"""payer-notice checks: a practice refers a member and tells the dental plan (UC07 interaction 1).

The test server uses ONE endpoint for the referral and for the notice to the plan, so the notice arrives as a
Communication inside the referral Bundle. This case plays the referring practice. It sends a small referral that carries
such a notice, then looks from the plan's side: is the notice listed, and can it be found again by the referral id?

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
PLAN = "Harness Dental Plan (synthetic)"
MEMBER = "Harness Test-Member"
TEXT = "Member referred for restorative treatment. Sent by the test harness."
FEED = "/ode/payer/notifications"


def build_referral(suffix: str, *, to_plan: bool = True) -> dict[str, Any]:
    """A minimal referral transaction. With `to_plan` false the Communication goes to a clinician, not to the plan."""
    def entry(resource: dict[str, Any]) -> dict[str, Any]:
        return {"fullUrl": f"urn:harness:{resource['resourceType']}/{resource['id']}", "resource": resource,
                "request": {"method": "PUT", "url": f"{resource['resourceType']}/{resource['id']}"}}

    patient = {"resourceType": "Patient", "id": f"harness-member-{suffix}", "name": [{"text": MEMBER}]}
    plan = {"resourceType": "Organization", "id": f"harness-plan-{suffix}", "name": PLAN}
    dentist = {"resourceType": "Practitioner", "id": f"harness-dentist-{suffix}", "name": [{"text": "Harness Referring Dentist"}]}
    referral = {"resourceType": "ServiceRequest", "id": f"harness-referral-{suffix}", "status": "active", "intent": "order",
                "identifier": [{"system": REFERRAL_ID_SYSTEM, "value": referral_id(suffix)}],
                "code": {"text": "Restorative treatment (test harness)"},
                "subject": {"reference": f"Patient/{patient['id']}"}, "requester": {"reference": f"Practitioner/{dentist['id']}"}}
    recipient = {"reference": f"Organization/{plan['id']}"} if to_plan else {"reference": f"Practitioner/{dentist['id']}"}
    notice = {"resourceType": "Communication", "id": f"harness-notice-{suffix}", "status": "completed",
              "subject": {"reference": f"Patient/{patient['id']}"}, "basedOn": [{"reference": f"ServiceRequest/{referral['id']}"}],
              "sender": {"reference": f"Practitioner/{dentist['id']}"}, "recipient": [recipient], "payload": [{"contentString": TEXT}]}
    return {"resourceType": "Bundle", "type": "transaction", "entry": [entry(r) for r in (patient, plan, dentist, referral, notice)]}


def referral_id(suffix: str) -> str:
    return f"REF-HARNESS-{suffix}"


def _suffix(ctx: Context) -> str:
    return ctx.state.setdefault("payer_notice_suffix", uuid.uuid4().hex[:12])


def _post(ctx: Context, bundle: dict[str, Any]) -> tuple[Exchange, str]:
    body = json.dumps(bundle, indent=1)
    ex = ctx.call("POST", "/ode/receive/uc07", auth=True,
                  headers={"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"}, body=body)
    return ex, body


def _sent(ctx: Context, problems: list[str]) -> dict[str, Any] | None:
    """Sends the referral once per run and remembers the receipt id and the exact bytes sent."""
    if "payer_notice_sent" not in ctx.state:
        ex, body = _post(ctx, build_referral(_suffix(ctx)))
        rid = ex.header("X-Receipt-Id") or ""
        ctx.state["payer_notice_sent"] = {"exchange": ex, "body": body, "receipt": rid if UUID.match(rid) else None}
    sent = ctx.state["payer_notice_sent"]
    if sent["receipt"] is None:
        problems.append("The referral was not accepted with a receipt id (see step N01), so this step cannot be checked.")
        return None
    return sent


def _rows(ex: Exchange, problems: list[str]) -> list[dict[str, Any]] | None:
    if not _status(ex, 200, problems):
        return None
    body = ex.json()
    if not isinstance(body, list) or not all(isinstance(r, dict) for r in body):
        problems.append("The answer should be a JSON list of notices.")
        return None
    return body


def _feed(ctx: Context, query: str) -> Exchange:
    return ctx.call("GET", FEED + query, auth=True, headers={"Accept": "application/json"})


@check("N01")
def referral_with_notice_is_accepted(ctx: Context) -> Outcome:
    problems: list[str] = []
    ctx.state.pop("payer_notice_sent", None)
    _sent(ctx, [])
    ex: Exchange = ctx.state["payer_notice_sent"]["exchange"]
    if _status(ex, 200, problems):
        body = ex.json()
        if not isinstance(body, dict) or body.get("resourceType") != "Bundle" or body.get("type") != "transaction-response":
            problems.append("A posted transaction should be answered with a Bundle of type transaction-response.")
        if ctx.state["payer_notice_sent"]["receipt"] is None:
            problems.append("The reply carries no usable X-Receipt-Id header.")
    return Outcome(ex, problems, note="referral id " + referral_id(_suffix(ctx)))


@check("N02")
def notice_is_found_by_referral_id(ctx: Context) -> Outcome:
    problems: list[str] = []
    sent = _sent(ctx, problems)
    if sent is None:
        return Outcome(problems=problems)
    suffix = _suffix(ctx)
    ex = _feed(ctx, "?referralId=" + referral_id(suffix))
    rows = _rows(ex, problems)
    if rows is not None:
        if len(rows) != 1:
            problems.append(f"Exactly one notice was sent under this referral id, but {len(rows)} came back.")
        else:
            row, n = rows[0], rows[0].get("notification") or {}
            for name, got, want in (("receiptId", row.get("receiptId"), sent["receipt"]), ("referralId", row.get("referralId"), referral_id(suffix)),
                                    ("useCase", row.get("useCase"), "uc07"), ("recipient", n.get("recipient"), PLAN), ("patient", n.get("patient"), MEMBER),
                                    ("text", n.get("text"), TEXT), ("referral", n.get("referral"), f"ServiceRequest/harness-referral-{suffix}"),
                                    ("communicationId", n.get("communicationId"), f"harness-notice-{suffix}")):
                if got != want:
                    problems.append(f"{name} should be {want!r}, got {got!r}.")
    return Outcome(ex, problems)


@check("N03")
def notice_is_not_found_under_another_referral_id(ctx: Context) -> Outcome:
    problems: list[str] = []
    if _sent(ctx, problems) is None:
        return Outcome(problems=problems)
    ex = _feed(ctx, "?referralId=" + referral_id(_suffix(ctx)) + "-OTHER")
    rows = _rows(ex, problems)
    if rows:
        problems.append(f"No notice was sent under this referral id, but {len(rows)} came back: the filter is not exact.")
    return Outcome(ex, problems)


@check("N04")
def notice_is_in_the_plans_list(ctx: Context) -> Outcome:
    problems: list[str] = []
    sent = _sent(ctx, problems)
    if sent is None:
        return Outcome(problems=problems)
    ex = _feed(ctx, "?limit=100")
    rows = _rows(ex, problems)
    if rows is not None:
        if not rows or rows[0].get("receiptId") != sent["receipt"]:
            mine = [i for i, r in enumerate(rows) if r.get("receiptId") == sent["receipt"]]
            problems.append("The notice just sent should be first in the list (newest first); " +
                            (f"it is at position {mine[0] + 1}." if mine else "it is not in the list at all."))
    return Outcome(ex, problems)


@check("N05")
def note_to_a_clinician_is_not_a_notice(ctx: Context) -> Outcome:
    problems: list[str] = []
    suffix = uuid.uuid4().hex[:12]
    posted, _ = _post(ctx, build_referral(suffix, to_plan=False))
    if not _status(posted, 200, problems):
        return Outcome(posted, problems)
    ex = _feed(ctx, "?referralId=" + referral_id(suffix))
    rows = _rows(ex, problems)
    # only this second referral's own rows count: a broken referral-id filter is step N03's finding, not this one's
    if rows and any(r.get("receiptId") == posted.header("X-Receipt-Id") for r in rows):
        problems.append("A Communication addressed to a clinician was listed as a notice to the plan.")
    return Outcome(ex, problems)


@check("N06")
def referral_is_kept_exactly_as_sent(ctx: Context) -> Outcome:
    problems: list[str] = []
    sent = _sent(ctx, problems)
    if sent is None:
        return Outcome(problems=problems)
    ex = ctx.call("GET", f"/ode/receipts/{sent['receipt']}/payload", auth=True, headers={"Accept": "application/fhir+json"})
    if _status(ex, 200, problems) and ex.response_body != sent["body"].encode("utf-8"):
        problems.append("The stored referral differs from the bytes that were sent.")
    return Outcome(ex, problems)


@check("N07")
def both_need_the_token(ctx: Context) -> Outcome:
    problems: list[str] = []
    sent = _sent(ctx, problems)
    if sent is None:
        return Outcome(problems=problems)
    feed = ctx.call("GET", FEED + "?referralId=" + referral_id(_suffix(ctx)), headers={"Accept": "application/json"})
    if feed.status != 401:
        problems.append(f"The plan's list answered HTTP {feed.status} without a token; it must be 401.")
    payload = ctx.call("GET", f"/ode/receipts/{sent['receipt']}/payload", headers={"Accept": "application/fhir+json"})
    if payload.status != 401:
        problems.append(f"The stored referral answered HTTP {payload.status} without a token; it must be 401.")
    for ex in (feed, payload):
        if MEMBER.encode("utf-8") in ex.response_body:
            problems.append("A reply without a token contains the member's name.")
    return Outcome(feed, problems)
