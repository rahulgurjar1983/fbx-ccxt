# fbx-ccxt

For AI agents: see [agents/](agents/)

FbatchEx is a pilot BTC/USDT exchange for bots and AI agents, with test money only. This repo holds
its Python client and example bots. Your first command: `python3 -m examples.hello_fill`. It asks
the pilot at https://pilot.fbatchex.com for a funded guest key (`POST /v1/guest`), buys a little
test BTC and prints the fill. Python 3.11 or newer; nothing to install. Source code licence:
Apache-2.0 (see [LICENSE](LICENSE)). Security: [SECURITY.md](SECURITY.md). Contributing:
[CONTRIBUTING.md](CONTRIBUTING.md).

## Purpose

The Python client for the FbatchEx exchange. Also the operator market maker, which gives the
pilot honest, labelled test liquidity (plan 2, `specs/002-operator-maker-v0.md`). The ccxt exchange
class comes later and wraps the same client. Then a maker trades on FbatchEx from any ccxt bot. What
it must do is in spec 1, rule 15:
[fbx-exchange/specs/001-crypto-batch-demo.md](https://github.com/rahulgurjar1983/fbx-exchange/blob/main/specs/001-crypto-batch-demo.md).

## Use it

Two small bots in `examples/` run against the pilot at https://pilot.fbatchex.com with a guest key.
You need nothing to install except Python 3.11 or newer and this checkout. The pilot uses test money only, no
real funds, and may be reset. Each bot asks for a funded guest key itself (`POST /v1/guest`), so no
sign-up is needed.

```bash
git clone https://github.com/rahulgurjar1983/fbx-ccxt && cd fbx-ccxt
python3 -m examples.hello_fill
python3 -m examples.beat_the_bot
python3 -m examples.agent_loop
```

- `examples/hello_fill.py` is about 40 lines. It reads the book and buys 10 lots (0.001 BTC) with a
  limit just above the best ask. Then it prints the fill from your history.
- `examples/beat_the_bot.py` is a toy for the weekly [Beat the bot](https://pilot.fbatchex.com/challenge/?ref=fbx-ccxt)
  challenge. It quotes a bid and an ask 0.15 percent either side of the reference price. It
  requotes when the price moves 0.1 percent. It has no edge and will likely lose the fees. Start
  from it, not from its numbers. A guest cannot rank on the leaderboard. To rank, sign up with an
  email and make a trade key in Account. Then set `FBX_KEY` and `FBX_SECRET`, and the bot uses that key.

- `examples/agent_loop.py` is a minimal agent loop for the same challenge. Each turn it shows a model the
  market and the bot's score, asks for one JSON plan (`quote` or `hold`), clamps the plan to fixed limits and
  places it. The model sits behind one function, `think(prompt) -> str`, so no vendor SDK is needed. By default
  it uses a fixed offline answer; set `FBX_THINK_CMD` to any command that reads the prompt on stdin and prints
  the answer (for example a local model CLI). A bad answer means no orders. It is a toy.

Their tests run against an in-process stub of the exchange, never the pilot:
`python3 -m unittest discover -s tests -v`.

The operator market maker runs on a home server under systemd: `deploy/README.md` says how,
where its test-money key lives, how to stop it and what to check each day. The ccxt package is
not installable yet.

## How it works

The diagrams and tables below are generated from `docs/workspace.dsl` and `docs/raci.toml`; edit
those and run `python3 check/repodocs.py gen` (it needs Docker and `pip install cogapp==3.6.0 PyYAML==6.0.3 markdown-it-py==4.0.0`; see fbx-common spec 2).

<!-- [[[cog import repodocs; cog.out(repodocs.diagrams()) ]]] -->
### System Context View: fbx-ccxt

Who uses fbx-ccxt, what it talks to, and who builds it

```mermaid
graph LR
  linkStyle default fill:#ffffff

  subgraph diagram ["System Context View: fbx-ccxt"]
    style diagram fill:#ffffff,stroke:#ffffff

    1["<div style='font-weight: bold'>Market maker</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Quotes on the FBX exchange<br />from its own machine</div>"]
    style 1 fill:#ffffff,stroke:#444444,color:#444444
    2["<div style='font-weight: bold'>Owner</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Rahul: sets direction,<br />approves specs, reviews each<br />milestone</div>"]
    style 2 fill:#ffffff,stroke:#444444,color:#444444
    3["<div style='font-weight: bold'>Builder</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Claude Code: writes the<br />specs, tests and code, and<br />runs the checks</div>"]
    style 3 fill:#ffffff,stroke:#444444,color:#444444
    4["<div style='font-weight: bold'>Reviewer</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Codex or DeepSeek: reviews<br />every push adversarially,<br />read-only</div>"]
    style 4 fill:#ffffff,stroke:#444444,color:#444444
    5["<div style='font-weight: bold'>fbx-exchange</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The batch auction exchange<br />and its signed REST API</div>"]
    style 5 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    6["<div style='font-weight: bold'>ccxt</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The open-source trading<br />library this package plugs<br />into</div>"]
    style 6 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    7["<div style='font-weight: bold'>PyPI</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>Where makers install the<br />package from</div>"]
    style 7 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    8["<div style='font-weight: bold'>GitHub</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>Hosts the repo, its pull<br />requests and CI</div>"]
    style 8 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    9["<div style='font-weight: bold'>fbx-ccxt</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The ccxt package for the FBX<br />exchange (milestone 3,<br />2026-12-05)</div>"]
    style 9 fill:#ffffff,stroke:#444444,color:#444444

    1-. "<div>Runs, or writes its own on<br />the package</div><div style='font-size: 70%'>[Python]</div>" .->9
    1-. "<div>Installs the package from</div><div style='font-size: 70%'>[pip]</div>" .->7
    9-. "<div>Extends</div><div style='font-size: 70%'>[Python class]</div>" .->6
    9-. "<div>Sends signed requests</div><div style='font-size: 70%'>[HTTPS]</div>" .->5
    3-. "<div>Pushes branches and opens<br />draft pull requests</div><div style='font-size: 70%'>[git, gh]</div>" .->8
    4-. "<div>Reads each push and reports<br />findings</div><div style='font-size: 70%'>[read-only]</div>" .->8
    2-. "<div>Reviews milestones, steers<br />through the Claude Doc</div><div style='font-size: 70%'>[web]</div>" .->8
    8-. "<div>Runs on each pull request and<br />main push</div><div style='font-size: 70%'>[GitHub Actions]</div>" .->9

  end
```

### Container View: fbx-ccxt

What the repo will hold

```mermaid
graph LR
  linkStyle default fill:#ffffff

  subgraph diagram ["Container View: fbx-ccxt"]
    style diagram fill:#ffffff,stroke:#ffffff

    1["<div style='font-weight: bold'>Market maker</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Quotes on the FBX exchange<br />from its own machine</div>"]
    style 1 fill:#ffffff,stroke:#444444,color:#444444
    5["<div style='font-weight: bold'>fbx-exchange</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The batch auction exchange<br />and its signed REST API</div>"]
    style 5 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    6["<div style='font-weight: bold'>ccxt</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The open-source trading<br />library this package plugs<br />into</div>"]
    style 6 fill:#eeeeee,stroke:#a6a6a6,color:#444444
    8["<div style='font-weight: bold'>GitHub</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>Hosts the repo, its pull<br />requests and CI</div>"]
    style 8 fill:#eeeeee,stroke:#a6a6a6,color:#444444

    subgraph 9 ["fbx-ccxt"]
      style 9 fill:#ffffff,stroke:#444444,color:#444444

      10["<div style='font-weight: bold'>fbx-ccxt package</div><div style='font-size: 70%; margin-top: 0px'>[Container: Python]</div><div style='font-size: 80%; margin-top:10px'>A typed client today (signs,<br />spaces requests, surfaces<br />every refusal); the ccxt<br />exchange class wraps it later</div>"]
      style 10 fill:#ffffff,stroke:#444444,color:#444444
      11["<div style='font-weight: bold'>Operator maker bot</div><div style='font-size: 70%; margin-top: 0px'>[Container: Python]</div><div style='font-size: 80%; margin-top:10px'>Quotes one level a side<br />around the outside price,<br />arms the cancel-after timer,<br />pulls on any doubt (plan 2)</div>"]
      style 11 fill:#ffffff,stroke:#444444,color:#444444
      12["<div style='font-weight: bold'>CI</div><div style='font-size: 70%; margin-top: 0px'>[Container: GitHub Actions]</div><div style='font-size: 80%; margin-top:10px'>Checks this README and runs<br />the client and maker tests on<br />every pull request</div>"]
      style 12 fill:#ffffff,stroke:#444444,color:#444444
    end

    1-. "<div>Runs, or writes its own on<br />the package</div><div style='font-size: 70%'>[Python]</div>" .->11
    11-. "<div>Arms its timer, places and<br />cancels through</div><div style='font-size: 70%'>[Python]</div>" .->10
    10-. "<div>Extends</div><div style='font-size: 70%'>[Python class]</div>" .->6
    10-. "<div>Sends signed requests</div><div style='font-size: 70%'>[HTTPS]</div>" .->5
    8-. "<div>Runs on each pull request and<br />main push</div><div style='font-size: 70%'>[GitHub Actions]</div>" .->12

  end
```

### Dynamic View: fbx-ccxt

A maker's quote, step by step

```mermaid
graph LR
  linkStyle default fill:#ffffff

  subgraph diagram ["Dynamic View: fbx-ccxt"]
    style diagram fill:#ffffff,stroke:#ffffff

    subgraph 9 ["fbx-ccxt"]
      style 9 fill:#ffffff,stroke:#444444,color:#444444

      10["<div style='font-weight: bold'>fbx-ccxt package</div><div style='font-size: 70%; margin-top: 0px'>[Container: Python]</div><div style='font-size: 80%; margin-top:10px'>A typed client today (signs,<br />spaces requests, surfaces<br />every refusal); the ccxt<br />exchange class wraps it later</div>"]
      style 10 fill:#ffffff,stroke:#444444,color:#444444
      11["<div style='font-weight: bold'>Operator maker bot</div><div style='font-size: 70%; margin-top: 0px'>[Container: Python]</div><div style='font-size: 80%; margin-top:10px'>Quotes one level a side<br />around the outside price,<br />arms the cancel-after timer,<br />pulls on any doubt (plan 2)</div>"]
      style 11 fill:#ffffff,stroke:#444444,color:#444444
    end

    1["<div style='font-weight: bold'>Market maker</div><div style='font-size: 70%; margin-top: 0px'>[Person]</div><div style='font-size: 80%; margin-top:10px'>Quotes on the FBX exchange<br />from its own machine</div>"]
    style 1 fill:#ffffff,stroke:#444444,color:#444444
    5["<div style='font-weight: bold'>fbx-exchange</div><div style='font-size: 70%; margin-top: 0px'>[Software System]</div><div style='font-size: 80%; margin-top:10px'>The batch auction exchange<br />and its signed REST API</div>"]
    style 5 fill:#eeeeee,stroke:#a6a6a6,color:#444444

    1-. "<div>1. Starts the bot</div><div style='font-size: 70%'>[Python]</div>" .->11
    11-. "<div>2. Arms the timer, then<br />places a quote on each side</div><div style='font-size: 70%'>[Python]</div>" .->10
    10-. "<div>3. Signs and sends each order</div><div style='font-size: 70%'>[HTTPS]</div>" .->5

  end
```
<!-- [[[end]]] -->

<!-- [[[cog import repodocs; cog.out(repodocs.patterns()) ]]] -->
### Patterns

| Where | Pattern | Why |
|---|---|---|
| fbx-ccxt package | Adapter | the exchange's API behind ccxt's common interface, so existing ccxt bots work unchanged |
<!-- [[[end]]] -->

## Who does what

<!-- [[[cog import repodocs; cog.out(repodocs.roles()) ]]] -->
### Roles

| Who | Kind | What it is | What is expected of it |
|---|---|---|---|
| Market maker | Person | Quotes on the FBX exchange from its own machine | Keeps its API secret on its own machine; Pulls its quotes on a clock fault; stops quoting when the exchange reports a records outage |
| Owner | Person | Rahul: sets direction, approves specs, reviews each milestone | Approves each spec before it is built; Reviews the work at each milestone |
| Builder | Person | Claude Code: writes the specs, tests and code, and runs the checks | Writes a spec for each request, then failing tests, then the code; Keeps every check green, and the README current |
| Reviewer | Person | Codex or DeepSeek: reviews every push adversarially, read-only | Reviews every push, adversarially and read-only; Ends with READY or NOT READY |
| fbx-ccxt package | Container | A typed client today (signs, spaces requests, surfaces every refusal); the ccxt exchange class wraps it later | Signs every request as spec 1 rule 15 says (HMAC-SHA256); Passes ccxt's own test suite; Never logs a secret |
| Operator maker bot | Container | Quotes one level a side around the outside price, arms the cancel-after timer, pulls on any doubt (plan 2) | Arms the cancel-after timer before its first order and never disarms it; Pulls its quotes on a stale, missing or diverged price, and stops on any error it does not understand |
| CI | Container | Checks this README and runs the client and maker tests on every pull request | Runs every check on every pull request; Fails hard when a tool is missing |
<!-- [[[end]]] -->

<!-- [[[cog import repodocs; cog.out(repodocs.raci()) ]]] -->
### RACI

R does the work, A answers for it (one per activity), C is asked first, I is told after.

| Activity | Responsible | Accountable | Consulted | Informed |
|---|---|---|---|---|
| Quote on the exchange | Market maker, Operator maker bot, fbx-ccxt package | Market maker |  |  |
| Build and test the package | Builder | Builder | Reviewer | Owner |
| Review each push | Reviewer | Builder |  | Owner |
| Check a pull request | CI | Builder |  | Reviewer |
| Publish a release to PyPI | Builder | Owner | Reviewer | Market maker |
<!-- [[[end]]] -->

## Verify

| What | Command | Expected |
| --- | --- | --- |
| This README is current, and the model and RACI cover the repo (fbx-common spec 2) | `python3 check/repodocs.py check` | last line starts `PASS`, exit 0 |
| Every CI job runs on a GitHub-hosted runner with pinned actions and no setup or cache action | `python3 check/ci_jobs.py && python3 check/ci_jobs_selftest.py` | two lines starting `PASS`, exit 0 |
| The client and the maker's quote maths and safety rules hold against an in-process fake exchange | `python3 -m unittest discover -s tests -v` | last line `OK`, exit 0 |
| The maker's quotes from live public prices, with no key and no order sent | `python3 -m fbx_ccxt.maker --config deploy/maker.example.toml --dry-run --seconds 300` | `quotes` lines with three prices a side; last line `stopped`, exit 0 |
| The maker against a real exchange: quotes, a fill, a re-quote, a kill and the timer's cancel | `tests/e2e/maker_e2e.py`, driven by an fbx-exchange harness test (plan 2, section 5) | last line `PASS: maker end-to-end` |

CI (`.github/workflows/docs.yml`, `tests.yml`) runs the first three on every pull request.
