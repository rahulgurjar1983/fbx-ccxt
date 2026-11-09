# Spec 1 (fbx-ccxt): the ccxt exchange class and the sample maker bot

Status: draft 4, after review rounds 1 to 3 (13, 7 and 6 findings, all taken); not approved. Risk
tier B (a feature on worthless test assets). Date: 2026-11-09.

## What this is

The first slice of fbx-ccxt, the Python ccxt package that fbx-exchange spec 1 promises ("Who uses
it": a maker runs a bot of under 50 lines "from a clean virtualenv, with one `pip install
fbx-ccxt`"; rule 15). It adds one ccxt exchange class, `fbx`, and the sample bot. Both talk to the
signed REST API as shipped today at `https://cert.fbatchex.com` (certification: test assets, a
faucet), read from fbx-exchange `8fc4a1c1ad68b716cf6cc49f55fbc000606a97a2` (main, with #38).
Nothing here changes a market rule. Where the API lacks something rule 15 names, see "Gaps".

## What it adds

| Path | What |
|---|---|
| `pyproject.toml` | name `fbx-ccxt`, version `0.1.0`, `requires-python = ">=3.12"`, one dependency `ccxt==4.5.90`; build backend hatchling, pinned |
| `fbx_ccxt/exchange.py`, `__init__.py` | `class fbx(ccxt.Exchange)` (`describe()`, `sign()`, `nonce()`, `fetch2()`, `handle_errors()`, the methods below); `from fbx_ccxt import fbx` |
| `fbx_ccxt/signing.py`, `units.py`, `errors.py`, `keyfile.py` | pure parts: the message, HMAC and nonce; ticks, lots and micro-USDT with `Decimal`, never a float in between; code → exception, and `HistoryGap`; the key file |
| `fbx_ccxt/maker.py` | the sample bot, run as `python -m fbx_ccxt.maker <key file>` |
| `tests/unit/`, `tests/integration/`, `check/` | the tests in "Done when"; `exchange_stack.sh` and `feed/` (the local stack), `codes.py`, `wheel.sh` |
| `.github/workflows/test.yml` | runs the tests (see "CI") |

The bot ships inside the package, so one `pip install` gives both. **ccxt is pinned to 4.5.90**
(PyPI upload 2026-10-23, the newest release at least two weeks old today; 4.5.92 is from
2026-11-04). Checked in the 4.5.90 wheel: the error classes used below exist (`OperationRejected`,
`AccountNotEnabled`, `ArgumentsRequired`, and `InvalidNonce` and `RequestTimeout` under
`NetworkError`), `precisionMode` `TICK_SIZE`, the `sign()` and `handle_errors()` signatures,
`fetch2()` signing again on each `maxRetriesOnFailure` retry, `coinbaseexchange`, and the checks in
`ccxt/test/exchange/base/` (`test_market`, `test_balance`, `test_order`, `test_trade`). Python: 3.12
is the floor (ccxt's own is 3.10); CI tests 3.12 and 3.14.10, the version the docs job pins. The
package is sync only in this slice (Open 2).

## The exchange class

- `describe()`: id `fbx`, `rateLimit` 50 ms (20 requests a second per account, spec 1 "Units and
  limits"), `enableRateLimit` true, `precisionMode` `TICK_SIZE`, `urls.api` the base URL (default
  `https://cert.fbatchex.com`; `http://` is refused unless the host is `127.0.0.1`, `::1` or
  `localhost`), `requiredCredentials` `apiKey` and `secret`, `timeout` 15,000 ms (not ccxt's 10,000:
  the server's worst case is about 11 s, 2.5 s key lookup, 2.5 s admission, 6 s answer wait).
- Credentials come from a key file (`{'keyFile': path}`, below) or from ccxt's own `apiKey` (the
  32-hex key id) and `secret` (64 hex). `uid` is set to the key file's `account`.
- One symbol, `BTC/USDT`; any other is `BadSymbol`. One type, `limit`.

### Units

| FBX | Meaning | ccxt |
|---|---|---|
| price, integer ticks | 0.01 USDT per BTC | float, read as `Decimal(str(price))`; not a whole number of ticks → `InvalidOrder` before any request (never rounded); then `× 100` |
| lots, integer | 0.0001 BTC | float, read as `Decimal(str(amount))`; truncated to the lot, never up; then `× 10000` |
| `usdt_*`, `fee_reserved` (strings), a fill's `fee` (integer) | micro-USDT (10^-6 USDT) | `Decimal(s).scaleb(-6)` |
| `btc_available`, `btc_reserved`, decimal strings | satoshis (record format 1; `engine.funds` counts satoshis since fbx-exchange #33; a faucet claim shows `"btc_available": "10000000"`, 0.1 BTC, as `crates/fbx-api/tests/http.rs` checks) | `Decimal(sats) / 10^8` |
| price × lots | micro-USDT, exactly (ticks × lots × 10^-6 USDT) | `cost` |
| `time`, `YYYY-MM-DDThh:mm:ss.ffffffZ` | UTC to the microsecond | `timestamp` in ms (truncated), `datetime` |

### Methods

`-` means ccxt's field is `None`. Every answer's `watermark` and `generation` go in `info`.

| ccxt method | FBX request | Filled | Notes |
|---|---|---|---|
| `fetch_markets` / `load_markets` | `GET /v1/markets`, unsigned | one market: `id`/`symbol` `BTC/USDT`, `base` BTC, `quote` USDT, `spot`, `active`, `precision` {amount 0.0001, price 0.01} from `lot`/`tick`, `limits.amount` {0.0001, `max_lots` × 0.0001}, `limits.price.min` 0.01, `maker` 0, `taker` 0, `percentage` false; `info` keeps `seal_interval_ms`, `taker_fee_micros` | also stores `generation`; the fee is flat, not a rate (below) |
| `fetch_status` | `GET /v1/markets` | `status` `ok` on 200; `maintenance` on 503 with the code in `info` | shows `stopped` or `records_unavailable`; a `clock` fault does not show here, as it refuses only orders and modifies |
| `fetch_balance` | `GET /v1/balance` | USDT `free` = `usdt_available`, `used` = `usdt_reserved`; BTC `free` = `btc_available`, `used` = `btc_reserved`; `total` = free + used | `fee_reserved` stays in `info` |
| `create_order(symbol, 'limit', side, amount, price, params)` | `POST /v1/orders` `{"client_id","side","price","lots","tif"}` | `id` = `order`, `clientOrderId`, `status` `open`, `side`, `price`, `amount`, `filled` 0, `remaining` = amount, `timeInForce` `GTC`/`IOC`, `type` limit; `timestamp` -, `fee` -, `trades` [] | `params.timeInForce` `GTC` (default) or `IOC`; `params.clientOrderId` (below) |
| `edit_order(id, symbol, 'limit', side, amount, price, params)` | `PATCH /v1/orders/{id}` `{"price","lots","expected"}` | `modified`: same `id`; `replaced`: `id` = `new`, `info.replaced` = old id; `queued`: `status` `open`, `info.reply` `queued` | `amount` and `expected`: below |
| `cancel_order(id)` | `DELETE /v1/orders/{id}` | `cancelled`: `status` `canceled`; `queued`: `status` `open`, `info.reply` `queued` | a queued cancel can still fill at the outcome; `already_filled` is `OrderNotFound` (Errors) |
| `cancel_all_orders(symbol)` | `DELETE /v1/orders` | one order per id: `cancelled` ones `canceled`, `queued` ones `open` with `info.reply` `queued` | the kill switch (rule 5) |
| `fetch_open_orders` | `GET /v1/orders/open` | `id`, `side`, `price`, `remaining` = `lots`, `timeInForce`, `status` `open`; `amount`, `filled`, `clientOrderId`, `timestamp` from this process's cache, else - | `batch`, `seq`, `fee_reserved`, `queued` in `info`; `batch` is null while the order's batch is open |
| `fetch_my_trades(symbol, since, limit, params)` | `GET /v1/history?from_gen&from_seq&limit` pages, kind `fill` | `id` = `<gen>:<seq>` of the fill record (rule 13's transaction id), `order`, `side`, `price`, `amount`, `cost`, `fee` {cost = the record's `fee`, USDT}, `takerOrMaker` `taker` if fee > 0 else `maker`, `timestamp` | consumes what it reads: the cursor below moves; `since` only filters what the cursor's read returns |
| `claim_faucet()` (FBX only) | `POST /v1/faucet` | `{'USDT': 10000, 'BTC': 0.1, 'info'}` on `done` | opens a new key's account first (spec 1b) |
| `fetch_history(gen, seq, limit)` (FBX only) | `GET /v1/history` | the raw page: `entries`, `next` | leaves the cursor alone; for a maker who reconciles by hand |

**Editing an order.** `amount` is the order's new remaining size (FBX's modify), not ccxt's usual
"order size": a batch order has no total after a partial fill. `expected` is `params['expected']`,
or failing that the remaining size this process last saw in its own replies for that order; if
neither is known, `ArgumentsRequired`. Never from a fresh `GET /v1/orders/open`. A stale
`expected` is refused with `changed_by_fill`.

**Trades.** `fetch_my_trades` consumes what it reads: each call moves the history cursor, so the
next call returns only later fills. A trade's side is never `None`: an order id is the sequence
number of its `order_accepted` record, so for an order not in its cache the class reads that record
once (`from_seq` = the id, `limit=1`) and caches the side. The cursor is a page's `next` as shipped,
`{gen, seq}` with `seq` the last seq + 1; on an empty page `next` is `null` and the cursor stays as
it was. It is kept in `<keyfile>.cursor`, owner-only (in memory without a key file), and a page's
cursor is saved at the start of the next call: delivery is at least once, the class drops repeats by
trade id within a process, and the docs say a restart may repeat the last page. `params['from']`
(`{gen, seq}`) overrides it. With no cursor file, the class starts at the `watermark` of
`/v1/markets` (a position with its own generation) and writes that start at once. On `off_chain` it
moves to the `recovery` position the server names and goes on, dropping repeats by trade id.

A stored cursor meets `range` in one case: its `next` came from an empty tail, where the server
filled in the generation of the moment, and a writer restart then wrote that seq under a new
generation. So on `range` the class retries once at the same seq with the error body's
`generation`; after one restart that reads on with nothing skipped. Only if that retry also answers
`range` does it move the cursor to `/v1/markets`' watermark, save it, and raise `HistoryGap` (an
`ExchangeError`) once, with the skipped span as `skipped = {'from': {gen, seq}, 'to': {gen, seq}}`;
the next call reads on from the watermark. Fills in that span show in `fetch_balance` but never in
`fetch_my_trades` (Gaps). `since` is a filter only: the class drops trades older than it from what
the cursor's read returns, and never moves the cursor for it.

**Client order id.** FBX needs an integer `client_id` from 0 to 2^53 − 1 on every order. A
`clientOrderId` given as an int or a decimal string is sent as is; anything else is `BadRequest`.
None given: 53 random bits (`secrets.randbits(53)`, 0 redrawn), not time-based. A repeat returns the
first answer and places nothing (rule 2). Every error from `create_order`, `edit_order` or
`cancel_*` carries the client id used as the attribute `client_order_id`, so the caller can retry
with it. ccxt's own retry (`maxRetriesOnFailure`, off by default) keeps the params and signs anew,
so it is safe. **`outcome_pending`** lasts only while the last batch's queued requests are applied.
The class retries after 100 ms, at most 20 times. A place with a made client id gets a new id each
try (a refused place is final and remembered under its id); a cancel, edit, cancel-all or faucet
claim is resent as is. A place with a given id cannot be resent under it and raises
`OperationRejected`; after the bound, everything else raises `ExchangeNotAvailable` (a
`NetworkError`), which the bot catches.

### Errors

Every error body is `{"code","message","watermark","generation"}`. The raised message is
`fbx <code>: <message>`, and the exception gets an `fbx_code` attribute.

| HTTP | FBX `code` | ccxt exception | Why |
|---|---|---|---|
| 409 | `funds` | `InsufficientFunds` | |
| 409 | `collar`, `no_reference`, `zero_size`, `too_large`, `self_trade`, `too_many_open`, `changed_by_fill` | `InvalidOrder` | the order or modify cannot stand |
| 409 | `unknown_order`, `already_filled`, `already_cancelled`, `already_expired` | `OrderNotFound` | ccxt's usual answer for an order that is gone; the docs tell the user to check `fbx_code`, since `already_filled` on a cancel means the order filled |
| 404 | `not_found` | `OrderNotFound` | a malformed order id in the path |
| 409 | `unknown_account` | `AccountNotEnabled` | the account opens on its first faucet claim |
| 409 | `faucet_used` | `OperationRejected` | once a UTC day |
| 409 | `account_exists` | `ExchangeError` | provisioning only; never expected here |
| 409 | `outcome_pending` | retried every 100 ms, at most 20 times; then `ExchangeNotAvailable`; a place with a given id: `OperationRejected` | the last batch's queued requests are being applied (above) |
| 409 | `off_chain` | in `fetch_my_trades`, handled: the cursor moves to `recovery`; from `fetch_history`, `ExchangeError` with `recovery` in the message | history only |
| 400 | `target`, `framing`, `body`, `range` | `BadRequest` | a client bug; but in `fetch_my_trades`, `range` is retried at the error's `generation`, then `HistoryGap` (Trades) |
| 401 | `header`, `signature`, `key` | `AuthenticationError` | |
| 401 | `nonce` | `AuthenticationError`, with `fbx_code` | the server answers `nonce` for a revoked or a suspended key too, and the message says so; our nonces never repeat, so it is not retried |
| 401 | `timestamp` | `InvalidNonce` | the clock is more than 5 s off; ccxt's usual class for a time window |
| 401 | `generation` | retried once inside `fetch2`, then `ExchangeNotAvailable` | below |
| 403 | `scope`, `address` | `PermissionDenied` | a read key, or the wrong address |
| 429 | `rate` | `RateLimitExceeded` | |
| 503 | `records_unavailable_pending` | `RequestTimeout` | the write may be recorded; ccxt's class for "check before you resend" |
| 503 | `stopped` (also the answer for `Refusal::Failed`) | on a write `RequestTimeout`; on a read `ExchangeNotAvailable` | a write may be recorded: reconcile by client id |
| 503 | `records_unavailable`, `resuming`, `clock`, `unavailable` | `ExchangeNotAvailable` | `clock` refuses orders and modifies only; cancels still work |
| 404 | none (no JSON) on `/v1/faucet` | `NotSupported` | no faucet (production) |
| other | any other code or a body that is not JSON | `ExchangeError` / `BadResponse` | |

`check/codes.py` reads every code in the pinned fbx-exchange source (`REJECTS`, `SignError::code`,
each `ApiError::new`) and fails if one is missing from `errors.py`, or if `errors.py` has a code the
source lacks.

### Not supported

`has` is false for each; calling one raises `NotSupported` with this reason.

| Method | Reason |
|---|---|
| market orders, `postOnly`, FOK, stop and trigger orders | rule 2: limit orders only, GTC or IOC; a batch needs a limit to build its curves |
| `fetch_ticker(s)`, `fetch_order_book`, `fetch_l2_order_book` | a batch auction has no continuous book, and rule 13 publishes nothing about the open batch; curves come only after the seal |
| `fetch_trades`, `fetch_ohlcv` | rule 15 lists `fetchTrades`, but the public trade report route is not shipped yet (see Gaps); OHLCV would be built from it |
| `watch_*` (websockets) | no websocket API; poll `/v1/history` |
| `fetch_order`, `fetch_orders`, `fetch_closed_orders` | no single-order route; a later slice rebuilds closed orders from history |
| `fetch_time` | no time route; sign with a clock within 5 s (NTP is enough) |
| deposits, withdrawals, transfers, margin, leverage | certification has a faucet only; custody is spec 3 |

## Batch semantics a ccxt user must know

- **Fills come at the seal, not on placement.** Seals follow a fixed UTC schedule every
  `seal_interval_ms` (60,000 on cert). The next seal is at `ceil(now / interval) × interval`.
  `create_order` returns `status: 'open'` and `filled: 0`; the order is in the open batch.
- **An order is sealed** from its batch's seal to that batch's outcome record (normally a few ms).
  A cancel or edit of a sealed order answers `queued` and applies right after the outcome, unless
  the outcome filled the order. Its final answer shows in history (`order_cancelled` with
  `queued_at`, or `request_refused`).
- **The price.** Everyone in a batch gets one price. When resting orders fill, the price is the
  marginal aggressive limit (rule 9), so a buyer should treat its limit as the price it pays.
- **The fee** is flat, 0.004 USDT (`taker_fee_micros`), paid once per batch by an aggressive order
  that fills in the batch it joined (a sell pays `min(0.004, cost)`); a passive fill pays 0 (rule
  7). Not a rate: `maker`/`taker` are 0, `calculate_fee` gives the flat amount, a trade's `fee` is
  the fill record's.
- **Learning fills.** Poll `fetch_my_trades` after each seal. History shows a record only once the
  bucket holds it (the reply wait), so fills appear about a second after the seal (spec 1 Done
  when 9: p99 under 1 s).
- **The generation.** Each request signs `FBX-Generation`, the newest generation the client knows,
  taken from `/v1/markets` and updated from every reply's `generation`. On 401 `generation` the
  client fetches `/v1/markets` once, re-signs with a new nonce and resends. That is safe for a write:
  the server refuses a stale generation before it looks up the key, so nothing was recorded.
- **Reconciling** (rule 15) needs the active-chain list and the backup position, which the API does
  not serve yet. This slice keeps each reply's watermark in `info` and handles `off_chain` in
  history; holding and rechecking replies waits for those reads (Open 6).

## Signing and the nonce

The message is the generation, the timestamp (Unix ms), the nonce, the method, the target (path
and query exactly as sent) and the lowercase hex SHA-256 of the body, joined by `\n`; the signature
is lowercase hex HMAC-SHA256 under the 32 secret bytes. Headers: `FBX-Key`, `FBX-Generation`,
`FBX-Timestamp`, `FBX-Nonce`, `FBX-Signature`. Bodies are compact JSON (`separators=(',', ':')`);
`GET` and `DELETE` send none. The server refuses a timestamp more than 5 s from its clock.

**Nonce: `ms × 1000 + c`**, with `ms` the wall clock in Unix milliseconds and `c` from 1 to 999. A
call in a new millisecond takes `c = 1`; another in the same millisecond takes `c + 1`; after 999 it
waits for the next millisecond. `ms` never moves back inside a process. This matches the published
vectors (`1793869200000001`, Unix microseconds).

- **One request at a time per key.** The server refuses a nonce not above the key's last one. So
  `fetch2` holds a per-key lock from drawing the nonce until the response arrives: requests on one
  key go out one at a time and in nonce order. Two processes or threads that need parallel requests
  use two keys.
- **Never repeats across restarts on one machine.** Every nonce made in millisecond `m` is at most
  `m × 1000 + 999`, below `(m + 1) × 1000`, the least nonce of any later millisecond. A restarted
  process starts at least a millisecond later, so its first nonce is above every earlier one, with
  no file. If the clock steps back across a restart, the server answers `nonce` until it passes.
- **Bound.** `ms × 1000 + 999 ≤ 2^53 − 1` holds while `ms ≤ 9,007,199,254,739`, in the year 2255.

## The key file

`fbx-exchange key create` prints one JSON line, `{"account","id","scope","secret"}`, which the maker
saves to a file. `keyfile.py` refuses the file if group or others can read it (owner-only, 0600),
and unless it is one JSON object with exactly those four keys: `account` and `id` 32 lowercase hex,
`scope` `trade` or `read`, `secret` 64 lowercase hex (32 bytes). The bot takes the file's path as
its one argument; a secret is never read from the command line or the environment, and never logged
(`verbose` shows the signature only; Done when 2).

## The sample maker bot

`fbx_ccxt/maker.py`, under 50 non-blank lines (a draft runs to 47 of 51), sync, no comments:

1. Reads the key file; refuses a `read` key.
2. Claims the faucet once at start (`faucet_used` is fine).
3. Each batch: sleeps until 300 ms after the next seal, reads the reference as the mid of Coinbase's
   level-1 book through ccxt's own `coinbaseexchange` (the same book rule 3 uses;
   `public_get_products_id_book({'id': 'BTC-USDT', 'level': 1})`, so no `load_markets` call), and
   prices a buy 0.1% below and a sell 0.1% above, rounded down to the tick, 0.001 BTC each. A quote
   is kept only if its price and its remaining lots both match the new quote, so it stays passive
   and pays no fee; any other order on that side is cancelled and the side placed again, unless a
   cancel answered `queued`: then the side is not placed this batch, and a second order left on it
   is cancelled next batch. It prints its fills from `fetch_my_trades`.
4. A per-side rejection (`InsufficientFunds`, `InvalidOrder` with `self_trade`) is logged; that side
   tries again next batch. `OrderNotFound` (a subclass of `InvalidOrder` in ccxt) from a cancel
   means that order filled or is gone: logged the same way, and the side waits a batch. A
   `NetworkError` (with `RequestTimeout` and `ExchangeNotAvailable`: a clock fault, a records
   outage, or `outcome_pending` past its bound) is logged, then a wrapped `cancel_all_orders` (it
   works during a clock fault), and the bot goes on.
5. It turns SIGTERM (`docker stop`, systemd) into SIGINT. Anything else that ends the loop (SIGINT,
   any other ccxt error, `HistoryGap`, an empty reference book) is caught as `BaseException`; the
   bot always calls `cancel_all_orders` and waits until `fetch_open_orders` is empty (queued
   cancels apply after the outcome). It exits 0 only on SIGINT or SIGTERM with no order open; if
   orders are open three intervals later, or the cause was anything else, it re-raises (non-zero).

`FBX_REFERENCE_URL` replaces Coinbase's base URL; `REQUESTS_CA_BUNDLE` gives the reference client a
private CA. The README documents both (the tests point them at the fake book below).

## Done when

Each test is written first and fails before its code. No test is skipped: a missing tool or a stack
that does not come up fails the run.

1. **Signing** (unit). `sign()` gives fbx-exchange's two published signatures byte for byte:
   `1252049a…3d64` for the `POST /v1/orders` vector and `91f21445…36c9` for the `GET /v1/history`
   one, and the POST message equals the published bytes with body hash `2758400f…d328`. The harness
   also checks these constants appear in `crates/fbx-api/tests/signing.rs` at the pinned commit.
2. **Units, nonce, key file, errors, ids** (unit). Each row of the units table both ways (for
   example 100,000.00 USDT ↔ 10,000,000 ticks; 0.00015 BTC → 1 lot; `"9899996000"` → 9,899.996 USDT;
   10,100,000 satoshis → 0.101 BTC); a price of 100,000.005 is `InvalidOrder` with no request sent.
   The nonce: strictly increasing over 10,000 calls in a tight loop on 4 threads, and a local stub
   server sees them arrive in nonce order; 999 in one frozen millisecond, then a wait. A key file at
   mode 0640 is refused; one with a fifth key is refused; a 63-hex secret is refused. Every code in
   the error table maps to its class (`stopped` both ways), and `check/codes.py` passes. A made
   client id is below 2^53 and not 0 (a stub draws 0 first); an error from `create_order` carries
   `client_order_id`. A stub answering `outcome_pending` 21 times: a made-id place is sent 21 times,
   100 ms apart, each with a new id, then raises `ExchangeNotAvailable`; a cancel is resent
   unchanged; a given-id place is sent once and raises `OperationRejected`. `edit_order` with no
   known `expected` raises `ArgumentsRequired`, sending nothing. `timeout` is 15,000. The cursor
   file is 0600; with no file the first read starts at `/v1/markets`' watermark; a page's `next` is
   written only at the start of the next call; `next: null` leaves it; a repeated trade id is
   dropped; a stub `off_chain` moves it to `recovery` and the read goes on; a stub `range` is
   retried once at the same seq with the error's `generation`, and reads on if that answers; a
   second `range` moves the cursor to the watermark and raises `HistoryGap` once, with `skipped`
   naming both positions, and the next call reads from the watermark; a `since` drops older trades
   and leaves the cursor where the read put it. With `verbose` on, a signed request's
   output does not contain the secret. Each structure from a recorded real answer passes ccxt's
   `test_market`, `test_balance`, `test_order` or `test_trade`.
3. **Against a real exchange** (integration, Docker). `check/exchange_stack.sh up` clones
   fbx-exchange at the pinned commit (and checks `git rev-parse HEAD`), makes secrets with its
   `deploy/make-secrets.sh`, and starts `deploy/compose.yaml` with its `check/smoke.compose.yaml`
   (the trusted fixed chrony line) and fbx-ccxt's `check/feed/compose.yaml`: a fake Coinbase
   level-1 book over TLS (bid 99,999.99, ask 100,000.01, the current time; a CA made per run), set
   as the exchange's `FBX_FEED_URL` and `FBX_FEED_CA`. It runs `FBX_ENVIRONMENT=local`,
   `FBX_SEAL_INTERVAL_MS=5000` (5 s leaves room to place two orders in one batch) and a random
   loopback port, and waits for `/v1/markets` 200 and one seal, as `docker_smoke.sh` does. The test
   then:
    - makes two trade keys, A and B, with `fbx-exchange key create --account new --scope trade`
      inside the exchange container, saved at mode 0600;
    - claims the faucet for both, keeps `/v1/markets`' watermark as `before`, and calls
      `fetch_my_trades` once on each key (empty; it writes the start);
    - just after a seal, places through the ccxt class a buy (A) and a sell (B), each 0.001 BTC at
      100,000.00, and checks that both show `batch: null` in `fetch_open_orders` (one open batch);
    - waits two seals; `fetch_my_trades` gives each one fill: `side` buy for A and sell for B, 0.001
      BTC at 100,000.00, cost 100 USDT, fee 0.004 USDT, `taker` (one candidate price, so rule 9
      gives 100,000.00); a second call on A gives nothing (the cursor moved); a second process on
      A's key, with no cache, reading with `params['from']` = `before` (not A's cursor file), also
      gets `side` buy;
    - `fetch_balance` to the micro-USDT: A USDT `9899996000` free and 0 used, BTC `10100000` satoshis; B
      USDT `10099996000`, BTC `9900000` satoshis (each starts at 10,000 USDT and 0.1 BTC, `10000000`
      satoshis, from the faucet).
4. **The bot** (integration, same stack). The harness sets `FBX_REFERENCE_URL` to the fake book and
   `REQUESTS_CA_BUNDLE` to its CA, and reads A's history with its own read key (`fbx-exchange key
   create --account <A> --scope read`) through `fetch_history`, never the bot's key, counting only
   records after `/v1/markets`' watermark taken before the bot starts. `python -m fbx_ccxt.maker
   <A's key file>` runs three batches with the mid fixed: exactly two `order_accepted` and no
   `order_rejected` (quotes kept). The fake book moves its mid 10 USDT: within two intervals two
   `order_cancelled` and two more `order_accepted`. A fault fixture (a chronyc script that prints an
   unsynchronised line while a flag file exists) refuses orders and the mid moves again: the bot
   cancels its quotes within two intervals, keeps running, and quotes again once the flag is gone.
   SIGINT: exit 0 within three intervals, `fetch_open_orders` empty; SIGTERM on a second run: the
   same. Against a stub whose open list never empties, it exits non-zero. Against a stub that answers
   one order with an unmapped code (an `ExchangeError`), it cancels all, waits for an empty open
   list, and exits non-zero.
5. **Install** (Docker not needed). `check/wheel.sh` builds the wheel, makes a new venv with no
   packages, runs `pip install` of the wheel alone, then `python -c "import fbx_ccxt;
   print(fbx_ccxt.fbx().id)"`, which prints `fbx`. `grep -c . fbx_ccxt/maker.py` (non-blank lines)
   is under 50.
6. `python3 check/repodocs.py check` passes, with `docs/workspace.dsl` and `docs/raci.toml` updated
   for the new paths and the test CI job.

**CI.** Items 3 and 4 need Docker and build fbx-exchange's images from source (minutes the first
time, cached after); on the box they run one at a time, like other Docker suites. fbx-exchange is
private: the clone uses a fine-grained token with Contents: read on fbx-exchange only, stored as
the fbx-ccxt Actions secret `FBX_EXCHANGE_READ_TOKEN`, and fails hard without it. Today CI runs
only repodocs, on `ubuntu-24.04`; GitHub-hosted runners are refused for billing. `test.yml` runs
every item on every pull request on `[self-hosted, fbx-heavy]`, so fbx-ccxt needs those runners:
Open 5 is a merge blocker, and no PR merges on a box's say-so.

## Gaps in the shipped API (for fbx-exchange; none blocks this slice)

- No route serves the active-chain list or the backup position, so rule 15 "Reconciling" cannot be
  done in full (Open 6); and no public trade report route, though rule 15 lists `fetchTrades`.
- `/v1/history` needs the generation at `from_seq`, which a client cannot learn for an older
  generation, so a full history from seq 1, or an older order's `order_accepted`, is not reachable
  after a writer restart. A cursor saved from an empty tail reads on after one restart (the retry at
  the error's generation), but after two it cannot: `HistoryGap` names the span it skips, and a fill
  there shows in `fetch_balance` but not in `fetch_my_trades`.
- `/v1/orders/open` lacks the client id, the original size, the accept time and the `sealed` flag.
- A rejection is remembered under its client id, `outcome_pending` included, so a place can retry
  that brief refusal only under a new client id. (The brief's `opening` ships as `resuming`.)

## Verify

| Command | Expected |
|---|---|
| `python -m pytest tests/unit -q -p no:cacheprovider` | all pass, 0 skipped, exit 0 |
| `FBX_EXCHANGE_READ_TOKEN=… check/exchange_stack.sh test` (Docker) | brings the stack up, runs `tests/integration`, all pass, stack removed, exit 0 |
| `check/codes.py <fbx-exchange checkout>` | `PASS`: every shipped code mapped, none extra |
| `check/wheel.sh` | prints `fbx`, exit 0 |
| `grep -c . fbx_ccxt/maker.py` | under 50 |
| `python3 check/repodocs.py check` | last line starts `PASS`, exit 0 |
| `python -m fbx_ccxt.maker ~/.config/fbx/cert-trade.json` (by hand, on cert) | two quotes, kept while the price holds, over three 60 s batches; on Ctrl-C, no open order, exit 0 |

## Open (for Rahul; recommended answer first)

1. **ccxt pin.** 4.5.90 (2026-10-23, the newest release at least two weeks old), moved by a PR
   that reruns every test. Or the newest, 4.5.92 (2026-11-04).
2. **Sync or sync and async.** Sync only now; `ccxt.async_support` in a later slice reusing
   `signing.py`, `units.py` and `errors.py`. The bot is sync, and one class halves the tests. Or
   both now.
3. **PyPI.** Install from a git tag (`pip install "fbx-ccxt @
   git+https://github.com/rahulgurjar1983/fbx-ccxt@v0.1.0"`) until milestone 3 (2026-12-05), then
   publish to PyPI with trusted publishing, with you accountable (RACI). The name `fbx-ccxt` is free
   on PyPI today. Or publish 0.1.0 now to hold the name.
4. **The bot's reference price.** Coinbase's level-1 mid through ccxt's `coinbaseexchange`, the same
   book rule 3 uses. The last clearing price is not an option yet: an account sees only its own
   fills until the public trade route ships.
5. **fbx-ccxt CI on the fleet (merge blocker).** Register `[self-hosted, fbx-heavy]` runners for
   fbx-ccxt (a user account's repos cannot share an org runner group), and move the docs job there
   too, since GitHub-hosted runs are refused. Registering runners on the fleet boxes is yours to
   approve, as it was for fbx-exchange. No PR of this slice merges until they run `test.yml`.
6. **Reconciling.** Accept slice 1 without holding and rechecking replies (certification, worthless
   assets), and ask fbx-exchange for a read of the active-chain list and backup position, plus the
   public trade route; slice 2 of fbx-ccxt uses them. Or hold this slice until they ship.
7. **Images for the tests.** Build fbx-exchange from source at the pinned commit. Or have
   fbx-exchange publish its images (GHCR) by digest so the tests pull them.
