"""A model of the test server's referral endpoint, receiving tests and stored resources, for the closing-loop tests.

It follows the contract of the real facade (POST /ode/receive/uc07, GET /ode/tests/receiving/{id}) and of HAPI behind
it (GET /fhir/{type}/{id}). Each switch in `modes` breaks one rule so a test can show the matching step fails. It is a
model, not the server: the run against the real server is the proof.
"""

from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.fake_server import TOKEN


def judge(resources: list[dict[str, Any]], modes: dict[str, bool]) -> list[dict[str, Any]]:
    by_type = {r["resourceType"]: r for r in resources}
    task, referral = by_type["Task"], by_type["ServiceRequest"]
    if task["status"] != "completed" and not modes.get("closes_everything"):
        return []
    outputs = [o["valueReference"]["reference"] for o in task.get("output", [])]
    results = {1: True, 2: "ClinicalImpression" in by_type, 3: "Procedure" in by_type,
               4: bool(outputs) or modes.get("ignore_outputs", False),
               5: not any(o.startswith("Communication/") for o in outputs) or modes.get("ignore_notes", False),
               6: referral["status"] == "active" or modes.get("ignore_referral", False)}
    if modes.get("no_summary_seen"):
        results[2] = False
    return [{"id": "RCV-5", "tests": [{"id": f"RCV-5.{n}", "result": "pass" if ok else "fail"} for n, ok in results.items()]}]


class FakeLoop:
    def __init__(self, **modes: bool) -> None:
        self.modes = modes
        self.receipts: dict[str, list[dict[str, Any]]] = {}
        self.stored: dict[str, dict[str, Any]] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status: int, body: Any = b"", headers: dict[str, str] | None = None) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/fhir+json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _authed(self) -> bool:
                return outer.modes.get("open") or self.headers.get("Authorization") == "Bearer " + TOKEN

            def do_GET(self):
                if not self._authed():
                    return self._send(401, b"Unauthorized")
                parts = self.path.strip("/").split("/")
                if parts[:3] == ["ode", "tests", "receiving"] and parts[3] in outer.receipts:
                    return self._send(200, {"groups": judge(outer.receipts[parts[3]], outer.modes)})
                if parts[0] == "fhir" and "/".join(parts[1:]) in outer.stored:
                    return self._send(200, outer.stored["/".join(parts[1:])])
                self._send(404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if not self._authed():
                    return self._send(401, b"Unauthorized")
                if self.path != "/ode/receive/uc07":
                    return self._send(404)
                resources = [e["resource"] for e in json.loads(body)["entry"]]
                changed = any(r["resourceType"] == "ServiceRequest" and r["status"] != "active" for r in resources)
                if changed and outer.modes.get("refuses_changed_referral"):
                    return self._send(422, {"resourceType": "OperationOutcome", "issue": []})
                for r in resources:
                    copy = dict(r)
                    if copy["resourceType"] == "ServiceRequest" and outer.modes.get("completes_referral"):
                        task = next(x for x in resources if x["resourceType"] == "Task")
                        if task["status"] == "completed":
                            copy["status"] = "completed"
                    outer.stored[f"{r['resourceType']}/{r['id']}"] = copy
                rid = str(uuid.uuid4())
                outer.receipts[rid] = resources
                self._send(200, {"resourceType": "Bundle", "type": "transaction-response"}, {"X-Receipt-Id": rid})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakeLoop":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
