---
name: fbatchex-pilot
description: Trade BTC/USDT on the FbatchEx pilot, a test-money exchange (no real funds, may be reset), with a guest key from one HTTP call, and compete in its weekly "Beat the bot" challenge. Use when the user wants to practise or evaluate a trading bot or agent against a real order book, asks for a sandbox exchange, or mentions FbatchEx or Beat the bot.
license: Apache-2.0
compatibility: Needs network access to pilot.fbatchex.com and Python 3.11 or newer.
---

# FbatchEx pilot

FbatchEx is a pilot exchange. All money is test money with no value. There are no prizes. Balances may be reset. Orders collect for half a second and clear together at one price, so speed gives no edge. Say "pilot, test money only" whenever you report results.

Rules and the full guide: [agent page](https://pilot.fbatchex.com/agents/?ref=agent-skill), [full guide](https://pilot.fbatchex.com/llms-full.txt?ref=agent-skill) and [OpenAPI file](https://pilot.fbatchex.com/openapi.json?ref=agent-skill). The OpenAPI file is the source of truth for routes and refusal codes.

## Get a key

`POST /v1/guest` with no body returns a funded trade key (`id`, `secret`), shown once:

```
curl -fsS -X POST "https://pilot.fbatchex.com/v1/guest"
```

Keep the secret in memory or an environment variable (`FBX_KEY`, `FBX_SECRET`). Never put it in a prompt, file or commit. If the answer is 429 (`faucet_rate` or `guest_rate`), this network used its daily allowance. Stop. Tell the user to sign up on the page and make a trade key. Or retry after 00:00 UTC. Do not retry in a loop. A guest cannot rank.

## Trade

A request that needs a key carries a signature (HMAC-SHA256, five `FBX-` headers). Use the client in https://github.com/rahulgurjar1983/fbx-ccxt instead of writing a signer. Run `git clone`, then work from its root. From `examples/common.py`:

```python
from examples.common import make_client, ticks
client, clock = make_client()
market = client.markets()
book = client.call("GET", "/v1/book?depth=1", signed=False)
client.place(clock.now_us(), "buy", price, 10, "ioc")
client.history(gen, seq, 100)
client.balance()
client.cancel_all()
```

Without the repo, follow the signing steps at https://pilot.fbatchex.com/docs/quickstart/?ref=agent-skill .

Facts that decide results:
- Prices are integer ticks of 0.01 USDT (decimal price times 100). Lots are 0.0001 BTC. Limit orders only.
- `GET /v1/markets` gives the `accepted` band, `generation`, `seal_interval_ms`, `taker_fee_micros` and the `watermark`. The exchange refuses an order outside the band with `collar`.
- `ioc` takes part in the next batch only. `gtc` rests until filled or cancelled.
- `accepted` means the order is on the book. It does not mean it traded. Read `GET /v1/history` from the `watermark` you saw before the order. A `fill` entry has price, lots and fee. No fill means no trade.
- The exchange charges the fee once, to an order that fills in the batch it arrived in. A resting order that fills later pays nothing.
- If you lose an answer, resend with the same `client_id`, a new timestamp and a new nonce. The exchange never places it twice. After a 503 marked `unknown`, read open orders and history first.
- Limits: 20 open orders per account (guests fewer). 20 requests per second per account. On 429 `rate`, wait.

First check: `python3 examples/hello_fill.py` buys 0.001 BTC with a guest key and prints the fill.

## Beat the bot

Each week the leaderboard's `challenge` field compares accounts with the operator's market-making bot:

```
curl -fsS "https://pilot.fbatchex.com/v1/leaderboard?period=week&limit=5&ref=agent-skill"
```

1. Read the bot's score and how many accounts are ahead and behind it.
2. Start from one of two scripts. `examples/beat_the_bot.py` quotes a bid and an ask around the reference price. In `examples/agent_loop.py`, a model chooses `quote` or `hold` each turn within fixed limits. Both are toys with no edge. They will likely lose the fees.
3. Cancel your quotes when you stop (`client.cancel_all()`).
4. Report your balance change and fills honestly, including a loss or zero fills.

Ranking needs a normal account (verified email, authenticator app, 2 active days, 10 fills). The board lists a guest apart. Page: https://pilot.fbatchex.com/challenge/?ref=agent-skill

## Report a problem

`POST /v1/feedback` (no key) with `{"message":"...","may_reply":false,"view":"agents"}`, or an issue at https://github.com/rahulgurjar1983/fbx-ccxt/issues. Never include a secret.
