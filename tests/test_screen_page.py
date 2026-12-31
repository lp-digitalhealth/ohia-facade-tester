"""The page itself, in a browser: needs Node.js, playwright-core and Chrome. Without them it is skipped, unless SCREEN_BROWSER=required."""

import json
import os
import subprocess
import threading
import time
import unittest
from pathlib import Path

from tester import screen
from tester.config import Config
from tester.exchange import Exchange

BRIDGE, SERVER = "https://bridge.test", "https://fhir.test"
NODE = "for (const m of ['playwright-core', 'playwright']) { try { require(m); process.exit(0); } catch (e) {} } process.exit(1);"


def has_browser() -> bool:
    try:
        return subprocess.run(["node", "-e", NODE], capture_output=True, cwd=Path(__file__).parent).returncode == 0
    except OSError:
        return False


class Http:
    """The first send is slow, the second is refused, the third gets no answer although it was taken."""

    def __init__(self):
        self.sent, self.taken = [], {}

    def request(self, method, url, *, headers=None, body=None, bearer=None):
        ex = lambda status, what, **k: Exchange(method, url, {}, "", status, {}, json.dumps(what).encode(), **k)
        if url == BRIDGE + "/360x/inbound":
            self.sent.append(headers["Content-Type"])
            number = list(self.screen._held)[-1]
            if len(self.sent) == 1:
                time.sleep(1.5)
            if len(self.sent) == 2:
                return ex(500, {"detail": "broken"})
            self.taken[number] = True
            return ex(-1, None, error="TimeoutError: timed out") if len(self.sent) == 3 else ex(200, {"referral_id": number, "loss_notes": []})
        return ex(200, {"entry": [{"resource": {"resourceType": "Task", "id": n, "status": "requested", "identifier": [{"value": n}]}} for n in self.taken if n in url]})


@unittest.skipUnless(has_browser() or os.environ.get("SCREEN_BROWSER") == "required", "no Node.js with playwright-core here")
class InTheBrowser(unittest.TestCase):
    def test_the_whole_way(self):
        http, made = Http(), []
        real = screen.Screen
        self.addCleanup(setattr, screen, "Screen", real)
        screen.Screen = lambda *a: made.append(real(*a)) or made[-1]
        server = screen.serve(Config(base_url=SERVER, api_token="a", bridge_url=BRIDGE, bridge_token="b"), 0, http)
        http.screen = made[0]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        ran = subprocess.run(["node", str(Path(__file__).parent / "screen_page.js"), f"http://127.0.0.1:{server.server_address[1]}/"],
                             capture_output=True, text=True, timeout=90)
        self.assertEqual((0, ""), (ran.returncode, ran.stderr))
        self.assertEqual(["application/xml", "application/zip", "application/zip"], http.sent)


if __name__ == "__main__":
    unittest.main()
