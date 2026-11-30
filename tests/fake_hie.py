"""A model of the test server's HIE seat and the receiving side behind it, for the hie-referral tests.

It follows the contract of the real facade (POST /hie/connie/fhir, GET /ode/hie/routes, GET /ode/receipts/{id},
GET /ode/receipts/{id}/payload, GET /ode/tests/receiving/{id}). Each switch in `modes` breaks one rule so a test can
show the matching step fails. It is a model, not the server: the run against the real jar is the proof.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.fake_server import TOKEN

SELF = "Organization/org-cornell-scott"


class FakeHie:
    def __init__(self, **modes: bool) -> None:
        self.modes = modes
        self.routes: list[dict[str, Any]] = []  # newest last
        self.receipts: dict[str, bytes] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status: int, body: Any = b"", headers: dict[str, str] | None = None, ctype: str = "application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _authed(self) -> bool:
                return outer.modes.get("open") or self.headers.get("Authorization") == "Bearer " + TOKEN

            def _refuse(self, text: str) -> None:
                self._send(422, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "invalid", "diagnostics": text}]},
                           ctype="application/fhir+json")

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                if not self._authed():
                    return self._send(401, b"Unauthorized", ctype="text/plain")
                if outer.modes.get("open") and self.headers.get("Authorization") is None and url.path == "/ode/hie/routes":
                    return self._send(200, list(reversed(outer.routes)))
                parts = url.path.strip("/").split("/")
                if url.path == "/ode/hie/routes":
                    return self._send(200, [] if outer.modes.get("no_log") else list(reversed(outer.routes)))
                if parts[:2] == ["ode", "receipts"] and len(parts) == 3 and parts[2] in outer.receipts:
                    return self._send(200, {"id": parts[2], "useCase": "uc07" if outer.modes.get("wrong_use_case") else "uc03"})
                if parts[:2] == ["ode", "receipts"] and len(parts) == 4 and parts[3] == "payload" and parts[2] in outer.receipts:
                    body = outer.receipts[parts[2]]
                    if outer.modes.get("rewrites"):
                        body = json.dumps(json.loads(body)).encode()
                    return self._send(200, body, ctype="application/fhir+json")
                if parts[:3] == ["ode", "tests", "receiving"] and len(parts) == 4 and parts[3] in outer.receipts:
                    hie = [] if outer.modes.get("no_hie_tests") else [{"id": "RCV-6", "tests": [{"id": "RCV-6.1", "result": "pass"}, {"id": "RCV-6.2", "result": "pass"}]}]
                    first = "fail" if outer.modes.get("server_test_fails") else "pass"
                    return self._send(200, {"groups": [{"id": "RCV-1", "tests": [{"id": "RCV-1.1", "result": first}]}] + hie})
                self._send(404)

            def do_POST(self):
                if self.path.split("?")[0].rstrip("/") != "/hie/connie/fhir":
                    return self._send(404)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if not self._authed():
                    return self._send(401, b"Unauthorized", ctype="text/plain")
                bundle = json.loads(body)
                resources = [e["resource"] for e in bundle.get("entry", [])]
                by_ref = {f"{r['resourceType']}/{r['id']}": r for r in resources}
                referral = next((r for r in resources if r["resourceType"] == "ServiceRequest"), None)
                if referral is None and not outer.modes.get("routes_anything"):
                    return self._refuse("The Bundle holds no ServiceRequest.")

                def org(ref: str) -> str | None:
                    r = by_ref.get(ref) or {}
                    return (r.get("organization") or {}).get("reference") if r.get("resourceType") == "PractitionerRole" else (ref if r else None)

                referral = referral or {}
                sender = org((referral.get("requester") or {}).get("reference", ""))
                recipient = org(((referral.get("performer") or [{}])[0]).get("reference", "")) or SELF
                now = datetime.now(timezone.utc).isoformat()
                route = {"id": str(uuid.uuid4()), "receivedAt": now, "forwardedAt": now, "hub": "Connie", "kind": "referral",
                         "referralId": next((i["value"] for i in referral.get("identifier", [])), None),
                         "sender": None if outer.modes.get("no_sender") else sender, "recipient": recipient, "entries": len(resources)}
                if recipient != SELF and not outer.modes.get("routes_anything"):
                    route.update({"forwardedAt": None, "outcome": "no-route", "receiptId": None})
                    if not outer.modes.get("forgets_refusals"):
                        outer.routes.append(route)
                    return self._refuse("No route for " + recipient)
                rid = str(uuid.uuid4())
                outer.receipts[rid] = body
                route.update({"outcome": "delivered", "receiptId": rid, "deliveredTo": "this server"})
                outer.routes.append(route)
                response = {"resourceType": "Bundle", "type": "transaction-response", "entry": [{"response": {"status": "201 Created"}} for _ in resources]}
                self._send(200, response, {} if outer.modes.get("no_route_header") else {"X-Route-Id": route["id"]}, "application/fhir+json")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakeHie":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
