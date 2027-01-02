"""The page itself, in a browser: needs Node.js, playwright-core and Chrome. Without them it is skipped, unless SCREEN_BROWSER=required."""

import base64
import json
import os
import re
import subprocess
import threading
import time
import unittest
from pathlib import Path

from tester import screen, xdm
from tester.config import Config
from tester.exchange import Exchange

BRIDGE, SERVER = "https://bridge.test", "https://fhir.test"
NODE = "for (const m of ['playwright-core', 'playwright']) { try { require(m); process.exit(0); } catch (e) {} } process.exit(1);"


def has_browser() -> bool:
    try:
        return subprocess.run(["node", "-e", NODE], capture_output=True, cwd=Path(__file__).parent).returncode == 0
    except OSError:
        return False


def xml_of(body: bytes) -> str:
    return xdm.read(body).message if body[:2] == b"PK" else body.decode()


class Http:
    """The first send is slow, the second is refused, the third gets no answer although it was taken."""

    def __init__(self):
        self.sent, self.taken, self.asked = [], {}, {}
        self.looks, self.slow = 0, (1, 2)          # the first lookup, of two searches, is slow

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        ex = lambda status, what, **k: Exchange(method, url, {}, "", status, {}, json.dumps(what).encode(), **k)
        if url == BRIDGE + "/360x/inbound":
            self.sent.append(headers["Content-Type"])
            number = re.search("REF-[0-9A-F]{8}", xml_of(body)).group()
            if len(self.sent) == 1:
                time.sleep(1.5)
            if len(self.sent) == 2:
                return ex(422, {"detail": "broken"})
            self.taken[number] = True
            return ex(-1, None, error="TimeoutError: timed out") if len(self.sent) == 3 else ex(200, {"referral_id": number, "loss_notes": []})
        if "/360x/outbox/" in url:                 # the dentist answers after the second time that somebody asks
            number = url.rpartition("/")[2]
            self.asked[number] = self.asked.get(number, 0) + 1
            answer = xdm.with_number((screen.testdata.use_case_folder("uc08") / "360x/uc08-kidney/04-accept/package.zip").read_bytes(), "REF-2027-008", number)
            return ex(200, {"messages": [] if self.asked[number] < 3 else [
                {"at": "2027-01-02T10:00:00+00:00", "event": "accept", "package": {"content_type": "application/zip", "content": base64.b64encode(answer).decode()}}]})
        self.looks += 1
        if self.looks in self.slow:
            time.sleep(1.2)
        return ex(200, {"entry": [{"resource": {"resourceType": "Task", "id": n, "status": "requested", "identifier": [{"value": n}]}} for n in self.taken if n in url]})


@unittest.skipUnless(has_browser() or os.environ.get("SCREEN_BROWSER") == "required", "no Node.js with playwright-core here")
class InTheBrowser(unittest.TestCase):
    def test_the_whole_way(self):
        http = Http()
        server = screen.serve(Config(base_url=SERVER, api_token="a", bridge_url=BRIDGE, bridge_token="b"), 0, http)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        ran = subprocess.run(["node", str(Path(__file__).parent / "screen_page.js"), f"http://127.0.0.1:{server.server_address[1]}/"],
                             capture_output=True, text=True, timeout=90)
        self.assertEqual((0, ""), (ran.returncode, ran.stderr))
        self.assertEqual(["application/xml", "application/zip", "application/zip"], http.sent)


if __name__ == "__main__":
    unittest.main()
