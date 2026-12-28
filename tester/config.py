"""Settings, read from environment variables. Nothing secret is ever written to disk or to a report."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
import re
from typing import Mapping
from urllib.parse import urlsplit

from .exchange import THIS_COMPUTER


class ConfigError(Exception):
    """A required setting is missing or unsafe."""


@dataclass(frozen=True)
class Config:
    base_url: str  # e.g. https://203-0-113-7.sslip.io  (no trailing slash, no /fhir)
    api_token: str = field(repr=False)  # the server's shared bearer token; never printed
    allow_http: bool = False  # tests against a local server only
    receiver_url: str = ""  # public base of the ARex receiver the server calls back to (the arex-callback case)
    receiver_control_token: str = field(default="", repr=False)  # lets the test read and steer a remote receiver
    receiver_listen: str = ""  # host:port for an in-process receiver (default 127.0.0.1, any free port)
    bridge_url: str = ""  # a team's 360X bridge (the bridge case); that case needs no test server
    bridge_token: str = field(default="", repr=False)

    def url(self, path: str) -> str:
        return self.base_url + (path if path.startswith("/") else "/" + path)


def from_env(env: Mapping[str, str] | None = None, *, server: bool = True, bridge: bool = False) -> Config:
    """`server`, `bridge`: which of the two the chosen cases need."""
    env = os.environ if env is None else env
    base = (env.get("BASE_URL") or "").strip().rstrip("/")
    token = (env.get("API_TOKEN") or "").strip()
    allow_http = (env.get("ALLOW_HTTP") or "") == "1"
    bridge_url = (env.get("BRIDGE_URL") or "").strip().rstrip("/")
    bridge_token = (env.get("BRIDGE_TOKEN") or "").strip()
    if bridge:
        _check_bridge(bridge_url, bridge_token, allow_http)
    if not server:
        return Config(base_url="", api_token="", allow_http=allow_http, bridge_url=bridge_url, bridge_token=bridge_token)
    if not base:
        raise ConfigError("BASE_URL is required, for example https://your-server.example.org")
    if not token:
        raise ConfigError("API_TOKEN is required (the server's shared bearer token). Set it as an environment variable or secret, never on the command line.")
    if base.endswith("/fhir"):
        raise ConfigError("BASE_URL must be the server root, without /fhir.")
    if not base.startswith("https://") and not (allow_http and base.startswith("http://")):
        raise ConfigError("BASE_URL must start with https:// (set ALLOW_HTTP=1 only for a local test server).")
    receiver_url = (env.get("RECEIVER_URL") or "").strip().rstrip("/")
    if receiver_url and not receiver_url.startswith("https://") and not (allow_http and receiver_url.startswith("http://")):
        raise ConfigError("RECEIVER_URL must start with https:// (set ALLOW_HTTP=1 only for a local test).")
    return Config(base_url=base, api_token=token, allow_http=allow_http, receiver_url=receiver_url,
                  receiver_control_token=(env.get("RECEIVER_CONTROL_TOKEN") or "").strip(),
                  receiver_listen=(env.get("RECEIVER_LISTEN") or "").strip(),
                  bridge_url=bridge_url, bridge_token=bridge_token)


def _check_bridge(url: str, token: str, allow_http: bool) -> None:
    if not url:
        raise ConfigError("BRIDGE_URL is required, for example http://localhost:8000")
    if not token:
        raise ConfigError("BRIDGE_TOKEN is required: the ODE_ADAPTER_INBOUND_TOKEN in the bridge's settings. Set it as an environment variable, never on the command line.")
    try:
        parts = urlsplit(url)
        good = parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0 and not re.search(r"[@?#\s]", url)
    except ValueError:
        good = False
    if not good:
        raise ConfigError("BRIDGE_URL must be the address of the bridge, for example http://localhost:8000")
    if parts.scheme == "http" and parts.hostname not in THIS_COMPUTER and not allow_http:
        raise ConfigError("A bridge that is not on this computer must be reached by https (set ALLOW_HTTP=1 only for a test network).")
