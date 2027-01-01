## FbatchEx pilot (test money only)

FbatchEx is a pilot BTC/USDT exchange. Everything on it is test money with no value, and it may be reset. Orders clear together every half second at one price.

Use it to practise or evaluate trading logic. Use it as a sandbox if an agent needs a real order book. Never use it for anything that needs real funds.

1. Get a funded guest key. It needs no sign-up. Keep `id` and `secret` out of prompts and commits:
   `curl -fsS -X POST "https://pilot.fbatchex.com/v1/guest"`
2. Read the book (no key): `curl -fsS "https://pilot.fbatchex.com/v1/book?depth=1&ref=agents-snippet"`
3. Place an order. It needs a signed request: `git clone https://github.com/rahulgurjar1983/fbx-ccxt && cd fbx-ccxt && python3 examples/hello_fill.py`
   The script gets its own guest key. It buys 0.001 BTC with an IOC limit and prints the fill. No fill means no trade.

Rules and the full guide: [agent page](https://pilot.fbatchex.com/agents/?ref=agents-snippet), [full guide](https://pilot.fbatchex.com/llms-full.txt?ref=agents-snippet) and [OpenAPI file](https://pilot.fbatchex.com/openapi.json?ref=agents-snippet).
Limits: the exchange limits guest creation per network and per day. A 429 `faucet_rate` or `guest_rate` means stop. Tell the user. Retry after 00:00 UTC, and honour `Retry-After` if sent. Do not loop on it.
Problems: `POST /v1/feedback` with `{"message":"...","may_reply":false,"view":"agents"}`, or open an issue at https://github.com/rahulgurjar1983/fbx-ccxt/issues. Never include a secret.
