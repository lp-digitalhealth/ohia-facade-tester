"""Load the published use cases into a team's own FHIR server: `python -m tester load-into-server`.

A command of its own. No test and no other command writes these records. It shows where it writes and what, and asks first.
For test servers only: it replaces records that have the same id.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import testdata
from .exchange import Exchange, HttpClient

FHIR = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json", "Prefer": "return=minimal"}
LOCAL = ("localhost", "127.0.0.1", "::1")


class Refused(Exception):
    """Nothing was written. The message says why."""


def check_address(server: str) -> str:
    server = server.strip().rstrip("/")
    parts = urlsplit(server)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise Refused("--server must be the base address of a FHIR server, for example http://localhost:8080/fhir")
    if parts.scheme == "http" and parts.hostname not in LOCAL:
        raise Refused("A server that is not on this computer must be reached by https.")
    return server


def entries_of(use_case: str, up_to: int | None, folder: Path | None = None) -> dict[str, dict[str, Any]]:
    """address -> Bundle entry, for all interactions up to this one. A later interaction's record takes the place of an earlier one."""
    if use_case == "g10":        # patient charts, without interactions
        if up_to is not None:
            raise Refused("g10 has no interactions. Load it without --up-to.")
        bundles = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(testdata.use_case_folder(use_case, folder).glob("fhir/*/*-bundle.json"))]
    else:
        there = testdata.interactions(use_case, folder)
        if up_to is not None and up_to not in there:
            raise Refused(f"{use_case} has no records for interaction {up_to}. It has: {', '.join(map(str, there))}.")
        bundles = [testdata.interaction_bundle(use_case, n, folder) for n in there if up_to is None or n <= up_to]
    entries: dict[str, dict[str, Any]] = {}
    for bundle in bundles:
        for entry in bundle["entry"]:
            address = f"{entry['resource']['resourceType']}/{entry['resource']['id']}"
            if entry.get("request") != {"method": "PUT", "url": address}:
                raise Refused(f"{use_case}: {address} is not published as a record with a fixed id. This tester can not load it twice safely.")
            entries[address] = entry
    if not entries:
        raise Refused(f"{use_case} has no FHIR records to load.")
    return entries


def load_into(server: str, use_cases: list[str], up_to: int | None, *, token: str = "", ask: Callable[[str], str] = input,
              say: Callable[[str], None] = print, http: HttpClient | None = None, folder: Path | None = None) -> bool:
    """True if every record is on the server."""
    server, http = check_address(server), http or HttpClient(timeout=300)
    held = testdata.loaded(folder)
    sets = {u: entries_of(u, up_to, folder) for u in dict.fromkeys(use_cases)}

    say(f"This writes to the FHIR server {server}")
    for use_case, entries in sets.items():
        wide = "" if use_case == "g10" else f", interactions up to {up_to or testdata.interactions(use_case, folder)[-1]}"
        say(f"  {use_case}{wide}: {len(entries)} records, test data version {held[use_case][:7]}")
    say("A record there with the same id is replaced. Use it only for a test server, never for one with real patients.")
    in_two: dict[str, list[str]] = {}
    for use_case, entries in sets.items():
        for address, entry in entries.items():
            if any(address in sets[u] and sets[u][address]["resource"] != entry["resource"] for u in sets if u != use_case):
                in_two.setdefault(address, []).append(use_case)
    if in_two:
        names = sorted({u for used in in_two.values() for u in used})
        say(f"{len(in_two)} records have the same id but not the same content in {', '.join(names)}: the last one stays. "
            "Use a server for each if that matters.")
    active = sorted({urlsplit(e["resource"].get("channel", {}).get("endpoint", "")).netloc for s in sets.values() for e in s.values()
                     if e["resource"]["resourceType"] == "Subscription" and e["resource"].get("status") in ("active", "requested")} - {""})
    if active:
        say(f"Some records are active Subscriptions. If your server runs them, it will try to send notices to: {', '.join(active)}")
    try:
        answer = ask("Write these records? Type yes: ")
    except EOFError:
        answer = ""
    if answer.strip().lower() != "yes":
        say("Nothing was written.")
        return False

    complete = True
    for use_case, entries in sets.items():
        complete = _write(server, use_case, entries, token, http, say) and complete
    return complete


def _write(server: str, use_case: str, entries: dict[str, dict[str, Any]], token: str, http: HttpClient, say: Callable[[str], None]) -> bool:
    ex = _send(server, "transaction", list(entries.values()), token, http)
    if ex.status == 200:
        statuses, refused = _statuses(ex, len(entries)), {}
        if statuses is None:
            say(f"FAIL {use_case}: the server answered 200, but not with one answer for each record. Look there before you go on.")
            return False
        count = Counter(s[:3] for s in statuses)
    elif ex.status in (400, 409, 412, 422):
        # All or nothing: the server stored none. So send them one by one in a batch, to name the ones that it refuses.
        # A record can need another one to be there first, so try again as long as more are taken.
        say(f"{use_case}: the server refused the records together ({_reason(ex)}). Now one by one.")
        count, refused, left = Counter(), {}, dict(entries)
        while left:
            ex = _send(server, "batch", list(left.values()), token, http)
            answers = (ex.json() or {}).get("entry", []) if ex.status == 200 else []
            if len(answers) != len(left):
                say(f"FAIL {use_case}: {_reason(ex)}. {len(entries) - len(left)} of {len(entries)} records were written.")
                return False
            refused = {}
            for address, a in zip(list(left), answers):
                status = str(a.get("response", {}).get("status", ""))
                if status[:1] == "2":
                    count[status[:3]] += 1
                else:
                    refused[address] = _outcome(a.get("response", {}).get("outcome")) or f"status {status}"
            if len(refused) == len(left):
                break
            left = {address: left[address] for address in refused}
    else:
        say(f"FAIL {use_case}: {_reason(ex)}. " + ("It is not known what was written." if ex.status in (-1,) or ex.status >= 500 else "Nothing was written."))
        return False

    # What counts is what the server gives back, not what it said
    missing = [a for a in entries if a not in refused and not _is_there(server, a, token, http)]
    for address, why in refused.items():
        say(f"  REFUSED {address}: {why}")
    for address in missing:
        say(f"  MISSING {address}: the server took it, but does not give it back")
    ok = not refused and not missing
    say(f"{'PASS' if ok else 'FAIL'} {use_case}: {len(entries) - len(refused) - len(missing)} of {len(entries)} records are on the server. "
        f"{count['201']} were new, {count['200']} were there before.")
    return ok


def _send(server: str, kind: str, entries: list[dict[str, Any]], token: str, http: HttpClient) -> Exchange:
    body = json.dumps({"resourceType": "Bundle", "type": kind, "entry": entries})
    return http.request("POST", server, headers=FHIR, body=body, bearer=token or None)


def _is_there(server: str, address: str, token: str, http: HttpClient) -> bool:
    ex = http.request("GET", f"{server}/{address}", headers={"Accept": "application/fhir+json"}, bearer=token or None)
    got = ex.json()
    return ex.status == 200 and isinstance(got, dict) and f"{got.get('resourceType')}/{got.get('id')}" == address


def _statuses(ex: Exchange, wanted: int) -> list[str] | None:
    entries = (ex.json() or {}).get("entry", [])
    statuses = [str(e.get("response", {}).get("status", "")) for e in entries]
    return statuses if len(statuses) == wanted and all(s[:1] == "2" for s in statuses) else None


def _outcome(outcome: Any) -> str:
    issues = outcome.get("issue", []) if isinstance(outcome, dict) else []
    texts = [i.get("diagnostics") or (i.get("details") or {}).get("text") or i.get("code", "") for i in issues if i.get("severity") in ("error", "fatal")]
    return "; ".join(t for t in texts if t)[:300]


def _reason(ex: Exchange) -> str:
    if ex.status == -1:
        return f"the server did not answer: {ex.error}"
    if ex.status in (401, 403):
        return f"{ex.status}: the server wants a token. Set it as FHIR_TOKEN"
    if ex.status in (301, 302, 307, 308):
        return f"{ex.status}: the server points to another address. Use that one"
    return f"{ex.status} {_outcome(ex.json())}".strip()
