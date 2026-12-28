"""Load the published use cases into a team's own FHIR server: `python -m tester load-into-server`.

A command of its own. No test and no other command writes these records. It shows where it writes and what, and asks first.
For test servers only: it replaces records that have the same id.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import testdata
from .exchange import THIS_COMPUTER, Exchange, HttpClient

FHIR = {"Content-Type": "application/fhir+json", "Accept": "application/fhir+json", "Prefer": "return=minimal"}


class Refused(Exception):
    """Nothing was written. The message says why."""


def check_address(server: str) -> str:
    server = server.strip().rstrip("/")
    try:
        parts = urlsplit(server)
        good = parts.scheme in ("https", "http") and parts.hostname and parts.port != 0
    except ValueError:
        good = False
    if not good or re.search(r"[^!-~]|[?#@]", server):
        raise Refused("--server must be the base address of a FHIR server, for example http://localhost:8080/fhir")
    if parts.scheme == "http" and parts.hostname not in THIS_COMPUTER:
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
    if re.search(r"[^!-~]", token):
        raise Refused("FHIR_TOKEN holds a space, a line break or another character that a token can not have.")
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
    count: Counter = Counter()
    refused: dict[str, str] = {}
    ex = _send(server, "transaction", list(entries.values()), token, http)
    if ex.status in (400, 409, 412, 422):
        # All or nothing: the server stored none
        say(f"{use_case}: the server refused the records together ({_reason(ex)}). Now one by one.")
        refused, stopped = _one_by_one(server, entries, token, http, count)
        if stopped:
            _say_refused(refused, entries, say)
            say(f"FAIL {use_case}: {stopped}. At least {sum(count.values())} of {len(entries)} records were written.")
            return False
    elif ex.status == 200:
        statuses = [_status(a) for a in _answers(ex)]
        if len(statuses) != len(entries) or any(s[:1] != "2" for s in statuses):
            say(f"FAIL {use_case}: the server answered 200, but not with one answer for each record. It is not known what was written.")
            return False
        count.update(s[:3] for s in statuses)
    else:
        nothing = 400 <= ex.status < 500 or ex.status in (301, 302, 307, 308)
        say(f"FAIL {use_case}: {_reason(ex)}. {'Nothing was written.' if nothing else 'It is not known what was written.'}")
        return False

    # What counts is what the server gives back, not what it said
    missing, changed = [], {}
    for address, entry in entries.items():
        if address not in refused:
            fields = _changed(server, address, entry["resource"], token, http)
            if fields is None:
                missing.append(address)
            elif fields:
                changed[address] = fields
    _say_refused(refused, entries, say)
    for address in missing:
        say(f"  MISSING {address}: the server took it, but does not give it back")
    for address, fields in changed.items():
        say(f"  CHANGED {address}: the server gives back something else than was published in: {', '.join(fields)}")
    ok = not refused and not missing
    say(f"{'PASS' if ok else 'FAIL'} {use_case}: {len(entries) - len(refused) - len(missing)} of {len(entries)} records are on the server"
        f"{f', {len(changed)} of them changed by it' if changed else ''}. "
        f"{count['201']} were new, {count['200']} were there before.")
    return ok


def _one_by_one(server: str, entries: dict[str, dict[str, Any]], token: str, http: HttpClient, count: Counter) -> tuple[dict[str, str], str]:
    """(refused record -> why, why it had to stop). A record can need others to be there first, so go on as long as more are taken.

    Records that point to each other in a circle can only go in together: those go as one transaction.
    """
    left, refused = dict(entries), {}
    while left:
        before = len(left)
        ex = _send(server, "batch", list(left.values()), token, http)
        answers = _answers(ex) if ex.status == 200 else []
        if len(answers) != len(left):
            return refused, _reason(ex)
        refused = {}
        for address, answer in zip(list(left), answers):
            if _status(answer)[:1] == "2":
                count[_status(answer)[:3]] += 1
                del left[address]
            else:
                refused[address] = _outcome((answer.get("response") or {}).get("outcome")) or f"status {_status(answer)}"
        if len(left) < before:
            continue
        for circle in _circles(left):
            ex = _send(server, "transaction", [left[a] for a in circle], token, http)
            answers = _answers(ex) if ex.status == 200 else []
            if len(answers) == len(circle) and all(_status(a)[:1] == "2" for a in answers):
                for address, answer in zip(circle, answers):
                    count[_status(answer)[:3]] += 1
                    del left[address], refused[address]
            elif ex.status in (400, 409, 412, 422):
                for address in circle:
                    refused[address] = f"{_reason(ex)} (sent together with {', '.join(a for a in circle if a != address)}: they point to each other)"
            else:
                return refused, _reason(ex)
        if len(left) == before:
            break
    return refused, ""


def _points_to(entry: dict[str, Any]) -> set[str]:
    return set(re.findall(r'"reference": "([A-Za-z]+/[A-Za-z0-9.-]+)', json.dumps(entry["resource"])))


def _circles(entries: dict[str, dict[str, Any]]) -> list[list[str]]:
    direct = {a: _points_to(e) & entries.keys() - {a} for a, e in entries.items()}
    reach = {}
    for a in direct:
        seen, todo = set(), [a]
        while todo:
            new = direct[todo.pop()] - seen
            seen |= new
            todo += new
        reach[a] = seen
    circles = {tuple(b for b in direct if b == a or (b in reach[a] and a in reach[b])) for a in direct}
    return [list(c) for c in sorted(circles) if len(c) > 1]


def _say_refused(refused: dict[str, str], entries: dict[str, dict[str, Any]], say: Callable[[str], None]) -> None:
    """First the records that are the cause, then those that only wait for them."""
    left = {a: entries[a] for a in refused}
    together = {a: set(c) for c in _circles(left) for a in c}
    waits = {a: sorted(_points_to(left[a]) & left.keys() - {a} - together.get(a, set())) for a in left}
    for address in sorted(refused, key=lambda a: bool(waits[a])):
        also = f" (it points to {', '.join(waits[address])}, also refused)" if waits[address] else ""
        say(f"  REFUSED {address}: {refused[address]}{also}")


def _send(server: str, kind: str, entries: list[dict[str, Any]], token: str, http: HttpClient) -> Exchange:
    body = json.dumps({"resourceType": "Bundle", "type": kind, "entry": entries})
    return http.request("POST", server, headers=FHIR, body=body, bearer=token or None)


def _answers(ex: Exchange) -> list[dict[str, Any]]:
    bundle = ex.json()
    entries = bundle.get("entry") if isinstance(bundle, dict) else None
    return [e if isinstance(e, dict) else {} for e in entries] if isinstance(entries, list) else []


def _status(answer: dict[str, Any]) -> str:
    return str((answer.get("response") or {}).get("status") or "")


def _changed(server: str, address: str, published: dict[str, Any], token: str, http: HttpClient) -> list[str] | None:
    """The published fields that come back with another content; None if the record does not come back.

    A server may add to a record. `meta` and `text` are its own to fill in.
    """
    ex = http.request("GET", f"{server}/{address}", headers={"Accept": "application/fhir+json"}, bearer=token or None)
    got = ex.json()
    if ex.status != 200 or not isinstance(got, dict) or f"{got.get('resourceType')}/{got.get('id')}" != address:
        return None
    return [f for f in published if f not in ("meta", "text") and not _holds(got.get(f), published[f])]


def _holds(got: Any, published: Any) -> bool:
    if isinstance(published, dict):
        return isinstance(got, dict) and all(_holds(got.get(k), v) for k, v in published.items())
    if isinstance(published, list):
        return isinstance(got, list) and len(got) == len(published) and all(map(_holds, got, published))
    return got == published


def _outcome(outcome: Any) -> str:
    issues = outcome.get("issue") if isinstance(outcome, dict) else None
    texts = [i.get("diagnostics") or (i.get("details") or {}).get("text") or i.get("code") for i in issues or []
             if isinstance(i, dict) and i.get("severity") in ("error", "fatal")]
    return "; ".join(str(t) for t in texts if t)[:300]


def _reason(ex: Exchange) -> str:
    if ex.status == -1:
        return f"the server did not answer: {ex.error}"
    if ex.status in (401, 403):
        return f"{ex.status}: the server wants a token. Set it as FHIR_TOKEN"
    if ex.status in (301, 302, 307, 308):
        return f"{ex.status}: the server points to another address. Use that one"
    return f"{ex.status} {_outcome(ex.json())}".strip()
