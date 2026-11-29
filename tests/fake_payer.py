"""A model of the test server's referral endpoint and the dental plan's list of notices, for the payer-notice tests.

It follows the contract of the real facade (POST /ode/receive/uc07, GET /ode/payer/notifications, GET
/ode/receipts/{id}/payload). Each switch in `modes` breaks one rule so a test can show the matching step fails. It is a
model, not the server: the run against the real jar is the proof.
"""

from __future__ import annotations

import json
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.fake_server import TOKEN


class FakePayer:
    def __init__(self, **modes: bool) -> None:
        self.modes = modes
        self.receipts: list[dict[str, Any]] = []  # newest last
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

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                if not self._authed():
                    return self._send(401, b"Unauthorized", ctype="text/plain")
                parts = url.path.strip("/").split("/")
                if url.path == "/ode/payer/notifications":
                    wanted = (query.get("referralId") or [None])[0]
                    rows = [{"receiptId": r["id"], "useCase": "uc07", "referralId": r["referralId"], "notification": n}
                            for r in reversed(outer.receipts) for n in r["notices"]
                            if wanted is None or outer.modes.get("ignore_filter") or r["referralId"] == wanted]
                    if outer.modes.get("oldest_first"):
                        rows.reverse()
                    return self._send(200, rows)
                if parts[:2] == ["ode", "receipts"] and len(parts) == 4 and parts[3] == "payload":
                    r = next((x for x in outer.receipts if x["id"] == parts[2]), None)
                    if r is None:
                        return self._send(404)
                    body = json.dumps(json.loads(r["body"])).encode() if outer.modes.get("reformat") else r["body"]
                    return self._send(200, body, ctype="application/fhir+json")
                self._send(404)

            def do_POST(self):
                if self.path.split("?")[0] != "/ode/receive/uc07":
                    return self._send(404)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if not self._authed():
                    return self._send(401, b"Unauthorized", ctype="text/plain")
                bundle = json.loads(body)
                resources = [e["resource"] for e in bundle["entry"]]
                by_ref = {f"{r['resourceType']}/{r['id']}": r for r in resources}

                def name(ref: dict[str, Any] | None) -> str | None:
                    target = by_ref.get((ref or {}).get("reference", ""))
                    n = (target or {}).get("name")
                    return n if isinstance(n, str) else (n[0].get("text") if n else None)

                referral = next((r for r in resources if r["resourceType"] == "ServiceRequest"), {})
                notices = []
                for c in resources:
                    if c["resourceType"] != "Communication":
                        continue
                    about = next((b["reference"] for b in c.get("basedOn", []) if b["reference"].startswith("ServiceRequest/")), None)
                    to = next((r for r in c.get("recipient", []) if r["reference"].startswith("Organization/")
                               or outer.modes.get("any_recipient")), None)
                    if about and to and not outer.modes.get("drop_notices"):
                        notices.append({"communicationId": c["id"], "recipient": name(to), "patient": name(c.get("subject")),
                                        "text": " ".join(p["contentString"] for p in c.get("payload", [])), "referral": about})
                rid = str(uuid.uuid4())
                outer.receipts.append({"id": rid, "body": body, "notices": notices,
                                       "referralId": next((i["value"] for i in referral.get("identifier", [])), None)})
                response = {"resourceType": "Bundle", "type": "transaction-response", "entry": [{"response": {"status": "201 Created"}} for _ in resources]}
                self._send(200, response, {} if outer.modes.get("no_receipt_header") else {"X-Receipt-Id": rid}, "application/fhir+json")

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakePayer":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
