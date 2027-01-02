# ohia-facade-tester

Tests the OHIA FHIR test server the way a real partner would, tests a team's own [360X bridge](https://github.com/lp-digitalhealth/ode-360x-adapter), and teaches developers new to FHIR what each step means.

Two purposes:

1. **Test the live server.** Run cases against a deployed server (`BASE_URL`) using its shared token (`API_TOKEN`). New use cases are added as new case files.
2. **Teach.** Each step in a case carries a plain-language explanation of the FHIR, OAuth and ARex ideas behind it. The same files drive the test runner and the teaching site.

It is deployed **separately** from the server it tests.

## Status

| Part | State |
|---|---|
| Runner, report format, redaction | Built, unit tested |
| `baseline` case (15 steps) | Built. Run against the live server (Oracle VM, behind Caddy and real HAPI) from a Windows computer on 2026-11-20: 15 of 15 passed (reported by the owner). Also run in the server repository's build (see below the table) |
| `patient-access` case (15 steps, UC07 interaction 6) | Built. Run against the live server on 2026-11-21: it found that Caddy's plain-text 401 hid the FHIR error (step P02); after the fix the owner reports 15 of 15. Also run in the server repository's build (see below the table) |
| `arex-callback` case (9 steps, UC04a) | Built. Run end to end on one machine against the **real server jar** (main) with a stand-in HAPI and the in-process receiver: 9 of 9 pass. Run again on 2026-12-22, with the current UC04a sample, against the server jar (`main`) and a real HAPI on one machine: 9 of 9. **Not** run against the live server, a public receiver, or a real client's ARex server. **Not** in the server repository's build |
| `payer-notice` case (7 steps, UC07 interaction 1) | Built. Run on one machine against the **real server jar** (branch `claude/happy-ptolemy-4egn1q`) with a stand-in HAPI: 7 of 7 pass. Since then also run against a real HAPI in the server repository's build (see below the table). **Not** run against the live server. It needs the server release that has `GET /ode/payer/notifications` |
| `hie-referral` case (7 steps, UC03 interaction 1) | Built. Plays the **medical sender** through the server's HIE seat. Run on one machine against the **real server jar** (`main` as of 2026-11-30, with a stand-in HAPI): 7 of 7. Since then also run against a real HAPI in the server repository's build (see below the table). **Not run against the live server.** |
| `closing-loop` case (9 steps) | Built, unit tested. Run on 2026-12-22 against the whole server as `deploy/` installs it (Caddy, HAPI, PostgreSQL, server jar from `main`) on one machine: 9 of 9. Also run in the server repository's build (see below the table). **Not** run against the live server |
| `bridge` case (16 steps, UC08) | Built. Tests a team's own 360X bridge, and needs no test server. Run against the released bridge 1.0.0 in every build here, also with the bridge broken on purpose at each step |
| Medical record screen (`python -m tester screen`, UC08) | Built, unit tested. A C-CDA alone was sent from a workstation to the live server on 2027-01-02 and stored there. The two packages and the dentist's answer were run only against the bridge and a small stand-in for the FHIR server |
| ARex receiver (`python -m tester receiver`) | Built and unit tested. **Not deployed**: it needs a public https host |
| GitHub Actions in this repository | The unit tests run on every pull request and on `main` (`.github/workflows/ci.yml`) |
| Teaching site, second-VM automation | Not built yet |

**In the server repository's build.** The server repository's `Build and test` workflow (`ohia-fhir-test-server`, `.github/workflows/ci.yml`, job `stack`) checks out this repository on every pull request and on `main`, starts the whole server as `deploy/` installs it (Caddy, HAPI, PostgreSQL, facade) on the build machine, loads the patient-access data, and runs `baseline`, `patient-access`, `payer-notice`, `hie-referral` and `closing-loop`. `arex-callback` is not in that list. The server's `docs/working-together/BUILD_LOG.md` ("The first automated builds (2026-12-09)"; before 2026-12-21 this was in `CURRENT_STATE.md`) reports 15 of 15, 15 of 15, 7 of 7 and 7 of 7 for its first runs. That is a build machine, not the live server. This repository's own workflow runs only the unit tests.

## Run it

You need Python 3 and Git.

```bash
git clone https://github.com/lp-digitalhealth/ohia-facade-tester.git
cd ohia-facade-tester
python -m tester load                     # the use cases, from ohia-test-data
pip install -r requirements.txt          # PyJWT and cryptography: only the arex-callback case needs them
export BASE_URL=https://your-server.example.org     # server root, no /fhir
export API_TOKEN=...                                  # never put this on the command line
python -m tester list
python -m tester run --case baseline --out results.json
```

Exit code 0 = every step passed, 1 = a step failed, 2 = bad configuration.

`BASE_URL` must start with `https://`. For a server on your own machine over plain http, also set `ALLOW_HTTP=1` (the same switch allows an http `RECEIVER_URL`).

### The use cases: `load`

The cases use the published use cases of [`ohia-test-data`](https://github.com/lp-digitalhealth/ohia-test-data). They are not kept in this repository. `load` fetches them into the folder `test-data/`; after that the cases need no network for them.

| Command | What it does |
|---|---|
| `python -m tester load` | Loads all use cases, or loads them again |
| `python -m tester load uc03 uc08` | Only these |
| `python -m tester load --version main` | The newest version, or a commit that you name |
| `python -m tester load --show` | Only shows which use cases and which version you have |

Without `--version` you get the version that the cases are checked with (`CHECKED_VERSION` in `tester/testdata.py`). `load` writes to no server. A case whose use case is not loaded does not run, and names the command. A report says which version was used.

### Put the use cases on your own FHIR server: `load-into-server`

This is a command of its own. No case and no other command does this. **It writes: use it only for a test server, never for one with real patients.** It shows the address and the use cases, and writes only after you type `yes`.

```bash
python -m tester load uc08
python -m tester load-into-server uc08 --server http://localhost:8080/fhir --up-to 4
```

- `--up-to 4` stops at interaction 4. Without it you get all of them.
- If the server wants a token, set it as `FHIR_TOKEN`. Never put it on the command line.
- Run it again to put the published records back. It adds none, and it removes none: records from a later interaction, or that you made yourself, stay.
- It reads each record back. It names each one that the server refused, does not give back, or changed.
- It loads the records of the interactions' Bundles. A few published records are in none, such as UC07's subscription for the child's parent and the records of its `provider-access` folder: load those by hand if you need them.
- Several use cases share some records (the same id). It says so when their content differs: the last one stays. Use a server for each use case if that matters.
- Some records are active Subscriptions. It shows where your server would send notices.

### The `patient-access` case

Plays a patient app against the server's `/patient-access/fhir` base (CARIN Blue Button 2.2.0): find the member by the payer online member ID, then read coverage and the two claims. It needs the server release that has that base (`ohia-fhir-test-server`, pull request 39, merged) and the payer-side data **loaded by the organizer** (`POST /ode/admin/seed-patient-access`). This case does not load it. If it is not loaded, the lookups fail with a message that says so.

```bash
python -m tester run --case patient-access --out results.json
```

It checks the member by business keys that the data repository defines for UC07 (the payer online ID, the Medicaid beneficiary ID, the claim numbers and the pre-authorization number). If those change in `ohia-test-data`, update the constants at the top of `tester/checks/patient_access.py`.

### The `arex-callback` case

Tests the part of UC04a that comes **after** a client sends a referral: the test server calls **back** to the client's ARex server to fetch the images. This harness plays the client. It sends the sample UC04a referral with image links that point at a receiver it controls (`tester/receiver.py`), then checks what the server answered, what its receipt says, and what the receiver itself saw (a signed token request it verified with the server's public key, the manifest read, each image downloaded). It also runs two bad-sender cases: a tampered image must not be saved, and a refused token must stop the pull and be reported.

**This case writes.** It stores the sample referral on the server and leaves receipts there. The sample uses the same resource ids as the UC04a sample a real tester sends, so running it overwrites that tester's copy on the same server (the known limit in the server's docs). Use it on a test server.

The sample is the Bundle published in `ohia-test-data`: run `python -m tester load uc04a` first.

The receiver must be reachable **from the server**:

- **Server on this machine** (local testing): nothing extra. The case starts the receiver itself on 127.0.0.1, on any free port (set `RECEIVER_LISTEN=host:port` to choose). `BASE_URL` must name `127.0.0.1` or `localhost`, which over http needs `ALLOW_HTTP=1`. The server must allow http and private addresses, which it does only with its two test-only flags (`facade.send.allow-http`, `facade.send.allow-private-targets`).
- **Server elsewhere** (a deployed server): run the receiver on a public https host, and tell the case where it is.

```bash
# on the public host (behind https, for example Caddy proxying to this port)
python -m tester load uc04a
export BASE_URL=https://the-test-server.example.org      # so the receiver can read the server's public key
export RECEIVER_CONTROL_TOKEN=...                         # long random; lets the case read and steer this receiver
python -m tester receiver --listen 127.0.0.1:8080 --public-url https://receiver.example.org

# wherever you run the tests
export RECEIVER_URL=https://receiver.example.org
export RECEIVER_CONTROL_TOKEN=...                         # the same value
python -m tester run --case arex-callback
```

The control token never appears in a report. Not built yet: the automation that creates the public receiver host, and a run of this case against the live server.

### The `bridge` case

Tests a [360X bridge](https://github.com/lp-digitalhealth/ode-360x-adapter) with the published messages and records of UC08. It plays the kidney practice that sends the referral, and the dental system that answers. **It needs only the bridge**, not the test server.

```bash
python -m tester load uc08
export BRIDGE_URL=http://localhost:8000
export BRIDGE_TOKEN=...                   # ODE_ADAPTER_INBOUND_TOKEN in the bridge's settings
python -m tester run --case bridge --out results.json
```

| Steps | What they check |
|---|---|
| K01, K02 | The bridge is set up for a test: it writes real packages (`xdm-zip`) and does not send them on (`capture`). A wrong token is refused |
| K03 to K07 | The referral arrives complete in each of its five forms, in the clinician's words, without added codes |
| K08, K09 | What could not be carried over is named. The same referral sent twice is stored once |
| K10 to K13 | The accept, the visit, the findings and the outcome go back as 360X, to the practice that sent the referral |
| K14 to K16 | A message about another patient is refused, a request to cancel is read, a damaged package is refused |

What is expected comes from the published messages. Not compared: message numbers, times, the dates of problems and findings, the priority, the dentist's name in the visit, and the wording of notes around the clinician's words. So a sentence that a bridge adds to its own note is not noticed, unless it denies a finding, names another tooth or adds a code.

**This case writes.** Each run leaves five invented referrals on the bridge, or on the FHIR server behind it, under new numbers, because a bridge refuses a new request under a number that is already in treatment. The clinician's letters stay as published, so they still name the published number. The message numbers (`MSH-10`) also stay as published, so they are the same at each run. Use the case only with a bridge and a server for tests. If K01 fails, no message is sent.

### Send a referral from a medical record screen: `screen`

You play the doctor in your browser. The page runs **on your computer**; the bridge and the FHIR server can be anywhere.

1. **Choose the transport:** a C-CDA alone, a 360X package with a C-CDA, a 360X package with a letter, or an HL7 v2 message alone. An older bridge may refuse the last one, and the page says so.
2. **Order it from the chart** of Angela Brooks (the published records of UC08): **Add order**, type `referral`, click into **Refer to** and choose the dentist, **Accept**, **Sign order**.
3. **Outgoing referrals:** the signed referral waits there as "To send", with what will be sent. **Send referral** sends exactly that to the bridge.
4. **Follow it:** what the bridge answered, the referral as it is stored on the FHIR server, and the dentist's answer. **Refresh status** looks again.
5. **Answer it as the dentist:** on the server's page (`/viewer/`), **Receiving practice**, open the referral, **Accept referral**. Then **Refresh status** on your screen: it collects the 360X answer from the bridge and shows "Accepted".

The steps follow what hospitals' public training sheets show for common record systems: order, details, sign, then a list of referrals to send. It is no copy of a product.

```bash
python -m tester load uc08
export BRIDGE_URL=https://your-bridge.example.org        # or http://localhost:8000
export BRIDGE_TOKEN=...
export BASE_URL=https://your-server.example.org          # the FHIR server behind the bridge, without /fhir
export API_TOKEN=...
python -m tester screen
```

In Windows PowerShell, write `$env:BRIDGE_URL = "https://your-bridge.example.org"` in place of `export`, and the same for the others.

- Without `BASE_URL` the last step asks the bridge itself. A bridge behind a gateway that opens only `/360x/inbound` does not answer that.
- The dentist's answer needs a bridge that keeps answers for the practice (`ODE_ADAPTER_IHE_TRANSPORT=mailbox`). Without it the screen shows only what the FHIR server has.
- A C-CDA alone, and an HL7 v2 message alone, need a bridge newer than 1.0.1. With an older one the page says so.
- **This writes.** Each send stores one invented referral, under a new number, where everybody who uses that server can see it. Use it only with test systems.
- The page is open only to this computer. The tokens stay in the tester; the page never gets them.

### The `payer-notice` case

Plays a referring practice that tells the member's dental plan about a referral (UC07 interaction 1). It sends a small referral whose Bundle carries the notice, then checks from the plan's side that the notice is listed and can be found again by the referral id, and that a note addressed to a clinician is not shown to the plan.

**This case writes.** It stores five labelled test resources per referral (two referrals per run) and leaves receipts on the server. Every resource id and the referral id carry a random suffix, so it does not overwrite anyone's sample. Use it on a test server.

```bash
python -m tester run --case payer-notice --out results.json
```

### The `closing-loop` case

Plays **both** practices, because the server does not act as the treating practice over the wire. It sends a referral, checks that it is not yet judged as closed, then sends the result back and checks that the server's six closing-the-loop tests (`RCV-5.1` to `RCV-5.6`) pass and that it now holds an active referral and a completed Task. It also sends three results that each break one rule and checks that each is reported. A result that marks the referral completed must be accepted and fail `RCV-5.6`: the server reports the change and does not refuse it. It does not test status updates sent from the server to the referring practice.

**This case writes.** It stores labelled test resources (four referrals per run) and leaves receipts on the server. Every resource id and the referral id carry a random suffix. On the server's page these receipts show failed tests for the attachment list and the plan notice (`RCV-2.1`, `RCV-4.1`): these small records carry neither.

```bash
python -m tester run --case closing-loop --out results.json
```

### The `hie-referral` case

Plays the medical sender in UC03: a pediatric practice refers a child to a dental health center through the health information exchange ("Connie"). It posts the published UC03 referral to the server's HIE seat (`POST /hie/connie/fhir`), then checks that the exchange delivered it to the dental receiver byte for byte, kept a custody record naming sender and recipient, refuses a referral it cannot route and a Bundle that is not a referral, and needs the token.

With this case the harness covers the first of the three UC03 seats: **a participant who brings a dental receiver or an HIE is not covered yet**; today the server plays both of those and the tester plays the sender.

**This case writes.** It stores the UC03 sample referral (44 records, the published Bundle, so the same content each time; run `python -m tester load uc03` first) and leaves a receipt and custody records. The two refused variants add only new, randomly named records to the Bundle and are refused before anything is stored. Use it on a test server.

```bash
python -m tester run --case hie-referral --out results.json
```

## Safety

- The token is read from the environment only and is replaced by `***` everywhere in the report, including inside response bodies.
- The `baseline` and `patient-access` checks are read-only; `arex-callback`, `payer-notice`, `hie-referral`, `closing-loop`, `bridge` and the medical record screen write and say so. The write-style probes (B05, P15) are built so that even a wrongly open server stores nothing.
- Reports name the target host only.

## Tests

```bash
python -m tester load
pip install "ode-360x-adapter[server,fhir] @ https://github.com/lp-digitalhealth/ode-360x-adapter/releases/download/v1.0.0/ode_360x_adapter-1.0.0-py3-none-any.whl"
python -m unittest discover -s . -t .
```

The unit tests run against a local model of the server (`tests/fake_server.py`) with switches that break one rule at a time, so each check is shown to fail when the thing it guards is broken. A model is not the server: the real run is the final proof. The `bridge` case is tested with the real, released bridge. Without it, those tests are skipped.

## Adding a case

1. Add `cases/<id>.json` with `id`, `title`, `needs` (the use cases that it reads, if any), and `steps` (each with `id`, `title`, `expect`, `why`).
2. Add a check function for each step id in `tester/checks/` using `@check("<id>")`.
3. `tests/test_baseline.py` fails if a step has no check, or a check has no step.
