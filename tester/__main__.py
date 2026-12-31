"""Command line: python -m tester list | load [USE CASE ...] | run [--case ID ...] [--out FILE] | load-into-server USE CASE ... --server URL | screen"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import ConfigError, from_env
from .own_server import Refused, load_into
from .runner import available_cases, load_case, run_cases
from . import testdata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tester", description="Test an OHIA FHIR test server like a real client.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the available cases")
    run = sub.add_parser("run", help="run cases against BASE_URL using API_TOKEN (both from the environment)")
    run.add_argument("--case", action="append", help="case id; repeat for several (default: all)")
    run.add_argument("--out", help="write the JSON report here")
    get = sub.add_parser("load", help="load the use cases from ohia-test-data, or load them again. The cases need them")
    get.add_argument("use_case", nargs="*", help="for example uc03 uc08 (default: all)")
    get.add_argument("--version", default=testdata.CHECKED_VERSION, help="a commit of ohia-test-data, or main for the newest (default: the version that the cases are checked with)")
    get.add_argument("--show", action="store_true", help="only show what is loaded")
    own = sub.add_parser("load-into-server", help="write use cases to YOUR OWN FHIR TEST server. Asks first. A token is read from FHIR_TOKEN")
    own.add_argument("use_case", nargs="+", help="for example uc03 uc08; all for every one that is loaded")
    own.add_argument("--server", required=True, help="the server's base address, for example http://localhost:8080/fhir")
    own.add_argument("--up-to", type=int, metavar="N", help="only the interactions up to this one (default: all)")
    rcv = sub.add_parser("receiver", help="run the ARex receiver the arex-callback case calls back to, on a public host")
    rcv.add_argument("--listen", default="0.0.0.0:8080", help="host:port to listen on (default 0.0.0.0:8080)")
    rcv.add_argument("--public-url", required=True, help="the https address the test server will use to reach this receiver")
    scr = sub.add_parser("screen", help="play the doctor in your browser: choose the transport, open the chart, send the referral to BRIDGE_URL, and follow it to the FHIR server at BASE_URL")
    scr.add_argument("--port", type=int, default=8765, help="the page's port on this computer (default 8765)")
    scr.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)

    if args.command == "list":
        print("\n".join(available_cases()))
        return 0

    if args.command == "receiver":
        return _run_receiver(args)

    if args.command == "screen":
        return _run_screen(args)

    if args.command in ("load", "load-into-server"):
        try:
            return _load(args) if args.command == "load" else _load_into_server(args)
        except (testdata.DataError, Refused) as e:
            print(str(e), file=sys.stderr)
            return 2

    ids = args.case or _cases_for_this_setup()
    unknown = [c for c in ids if c not in available_cases()]
    if unknown:
        print("Unknown case(s): " + ", ".join(unknown), file=sys.stderr)
        return 2
    try:
        cfg = from_env(server=any(not _for_a_bridge(c) for c in ids), bridge=any(map(_for_a_bridge, ids)))
    except ConfigError as e:
        print("Configuration error: " + str(e), file=sys.stderr)
        return 2

    held = testdata.loaded()
    # With a receiver on another machine, that one holds the use case
    needed = {u: c for c in ids if not (c == "arex-callback" and cfg.receiver_url) for u in load_case(c).get("needs", [])}
    missing = sorted(set(needed) - set(held))
    if missing:
        for u in missing:
            print(f"The case {needed[u]} needs the use case {u}, which is not loaded.", file=sys.stderr)
        print(f"Nothing was run. Load it first: python -m tester load {' '.join(missing)}", file=sys.stderr)
        return 2
    for u in sorted(needed):
        if held[u] != testdata.CHECKED_VERSION:
            print(f"Note: {u} is version {held[u][:7]} of the test data. The cases are checked with {testdata.CHECKED_VERSION[:7]}.")

    report = run_cases(ids, cfg)
    report["test_data"] = {u: held[u] for u in sorted(needed)}
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _print(report)
    return 0 if report["summary"]["failed"] == 0 else 1


def _for_a_bridge(case_id: str) -> bool:
    return load_case(case_id).get("target") == "bridge"


def _cases_for_this_setup() -> list[str]:
    """Without --case: the cases of the test server, of the bridge, or both, by which addresses are set."""
    bridge, server = bool(os.environ.get("BRIDGE_URL")), bool(os.environ.get("BASE_URL"))
    return [c for c in available_cases() if (bridge if _for_a_bridge(c) else server or not bridge)]


def _load(args) -> int:
    if not args.show:
        done = testdata.load(args.use_case, args.version)
        print(f"Loaded {', '.join(done)}: version {next(iter(done.values()))[:7]} of ohia-test-data.")
    held = testdata.loaded()
    if args.show or len(held) > len(done):
        print("This tester holds:" if held else "No use case is loaded.")
        for use_case, version in held.items():
            print(f"  {use_case}  {version[:7]}{'' if version == testdata.CHECKED_VERSION else '  (the cases are checked with another version)'}")
    return 0


def _load_into_server(args) -> int:
    use_cases = list(testdata.loaded()) if args.use_case == ["all"] else args.use_case
    if not use_cases:
        raise testdata.DataError("No use case is loaded. Load them first: python -m tester load")
    if args.use_case == ["all"] and args.up_to is not None:
        raise Refused("--up-to needs the use cases by name: they do not have the same interactions.")
    if args.use_case == ["all"]:        # the ones that have FHIR records
        use_cases = [u for u in use_cases if u == "g10" or testdata.interactions(u)]
    return 0 if load_into(args.server, use_cases, args.up_to, token=(os.environ.get("FHIR_TOKEN") or "").strip()) else 1


def _run_screen(args) -> int:
    import webbrowser

    from . import screen

    try:
        cfg = from_env(server=bool((os.environ.get("BASE_URL") or "").strip()), bridge=True)
        if not (cfg.api_token + cfg.bridge_token).isascii():
            raise ConfigError("API_TOKEN or BRIDGE_TOKEN has a character that no token has, such as a curly quote. Copy it again.")
        screen.chart()                    # says at once if UC08 is not loaded
        server = screen.serve(cfg, args.port)
    except (ConfigError, testdata.DataError) as e:
        print(str(e), file=sys.stderr)
        return 2
    except (OSError, OverflowError) as e:
        print(f"The page can not start on port {args.port}: {e}. Choose another with --port.", file=sys.stderr)
        return 2
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Open {address} in your browser. Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _run_receiver(args) -> int:
    import time

    from .receiver import ArexReceiver, ReceiverError

    base = (os.environ.get("BASE_URL") or "").strip().rstrip("/")
    token = (os.environ.get("RECEIVER_CONTROL_TOKEN") or "").strip()
    if not base:
        print("Configuration error: BASE_URL (the test server) is required so the receiver can read its public key.", file=sys.stderr)
        return 2
    host, _, port = args.listen.rpartition(":")
    try:
        receiver = ArexReceiver(server_base=base, listen=(host or "0.0.0.0", int(port)), public_url=args.public_url,
                                control_token=token or None).start()
    except (ReceiverError, testdata.DataError, ValueError, OSError) as e:
        print("Receiver error: " + str(e), file=sys.stderr)
        return 2
    print(f"ARex receiver listening on {args.listen}, advertised as {receiver.public_url}. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        receiver.stop()
    return 0


def _print(report: dict) -> None:
    print(f"Target: {report['target']}   {report['generated_at']}")
    for case in report["cases"]:
        print(f"\n{case['title']}  [{'PASS' if case['passed'] else 'FAIL'}]")
        for step in case["steps"]:
            print(f"  {'PASS' if step['passed'] else 'FAIL'}  {step['id']}  {step['title']}")
            for problem in step["problems"]:
                print("        - " + problem)
    s = report["summary"]
    print(f"\n{s['passed']} of {s['steps']} steps passed, {s['failed']} failed.")


if __name__ == "__main__":
    sys.exit(main())
