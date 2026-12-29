# Plan 2 (fbx-ccxt): the operator market maker, v0

Status: plan, 2026-12-04. Class B (an API client on test money). Source: fbx-exchange plan 1zl
(`specs/001zl-operator-market-maker.md` on the cancel-after timer branch, #260), sections 5, 6, 9
track 2 and 10, and the owner's decisions of 2026-11-30. A tester asked "how do you get liquidity
on this market": the pilot's book is empty unless two testers cross.

## 1. What v0 is

The smallest bot that makes the pilot's book two-sided and tradable, safely. It is an ordinary
API client on its own account, with public data only, run on a home server, never on the
exchange host. It is plan 1zl slice C4 cut to what one market and one account need.

## 2. Build or buy (searched 2026-12-04)

Hummingbot (Apache 2.0) drives a venue through a connector: its spot connector standard (v2.1,
hummingbot.org/developers/connectors) wants REST and WebSocket order-book and user-stream data
sources, and FBX has neither a current book nor a push stream, so the user stream would have to
be rebuilt on polling; the outside review put that at 7 to 12 days. OctoBot's market-making
distribution (GPL-3.0) quotes around another venue's price but reaches a venue only through a
ccxt class (docs.ccxt.com, "CCXT vs OctoBot"), and the FBX ccxt class does not exist yet
(`fbx-ccxt` README: not installable). Neither knows the cancel-after timer, which the owner made
a hard gate, or batch semantics (a sealed order's cancel is queued until the outcome).

So v0 is a small typed client (`fbx_ccxt/client.py`, standard library only) plus a strategy
(`fbx_ccxt/maker/`), the outside review's "minimal adapter plus strategy" path at its smallest.
The later ccxt class (plan 1zl C1) wraps `Client` and its `Refusal` codes; it does not replace
them.

## 3. Behaviour

| Rule | v0 |
| --- | --- |
| Price | Quotes centre on the outside mid `m`: Coinbase's BTC-USDT level-1 book, the source and checks of spec 1 rule 3 (both sides, not crossed, not in auction, under 5 s old, at most 1 s ahead). Bid ≤ `m(1 − w)` rounded down, ask ≥ `m(1 + w)` rounded up (policy 2). |
| Band | Each quote is clipped into `/v1/markets` `accepted` (bid ≤ `buy_max`, ask ≥ `sell_min`). |
| Pull | `reference` or `accepted` `null`, the outside mid missing or stale, the generation changed: cancel all at once. |
| Divergence | The exchange's `reference` more than 1% from `m`: cancel all; quote again only within 0.5% (policy 3). |
| Off-market | A live bid above `m` or ask below `m`: cancel it at once. |
| One commitment per batch | Quote changes start at least 150 ms into a batch and at most once every 2 s; safety stops cancel at once (policy 4). |
| Re-quote | A fill, `m` moving more than 10 bp from the quoted mid, or a missing quote. Per side: cancel first; a queued cancel blocks the new quote until the old order is gone. |
| Own orders | Never places an order that would cross one of its own open orders, a queued cancel included. |
| Caps | Per side `levels × lots` ≤ 50 lots (0.005 BTC, plan 6.3); at most 4 open orders; open notional at most 1,000 USDT; inventory within ±400 lots (0.04 BTC) of the UTC day's start: the side that would breach is not quoted. |
| Loss | Marked to `m`, more than 300 USDT below the UTC day's start: stop (exit 4, no restart). |
| Rate | 4 signed requests a second, burst 4 (the account allows 20 a second). A 429 waits `Retry-After` (else 2^n s, at most 30 s); 5 in a row: stop. |
| Timer | Armed (`timer_ms` 30,000) before the first order; re-armed every 10 s; a lost answer resends the same `op`; stop when the committed deadline is under 10 s away (the store may take `LOOKUP_BOUND` 2.5 s to answer). |
| Start | Arm the timer, cancel leftovers, wait until none is open, then quote. |
| Stop | Stop file or SIGTERM: cancel all, wait until none is open, exit 0. Any error it does not understand: the same, exit 3. The timer is never disarmed. |
| Logs | JSON lines on standard output, no secret, no header. |

**Minimum spread.** Rule 9 step 2 gives resting orders the aggressive side's price, so a hit on a
resting quote trades at the aggressor's limit, which is the quote's price or better for the bot:
a stale quote costs at most its distance past the new fair price, never more. Two things bound
that distance. (1) `w` must exceed the re-quote threshold (checked at load: `half_spread_bp >
requote_bp`), so between re-quotes a quote stays on its side of `m`; a move past it is the
off-market stop. (2) Rule 6 refuses an account's crossing buy and sell, and a sealed order's
cancel is queued to the outcome; a re-centred bid `m'(1 − w)` crosses the old ask `m(1 + w)` only
if `m'/m > (1 + w)/(1 − w)`, about `1 + 2w` (1% at `w` = 0.5%), and the bot checks every new order
against its own open and cancelling orders first, so the exchange's `self_trade` refusal is never
reached; if it is, the bot stops.

## 4. Deferred from plan 1zl (not v0)

Kraken cross-check of the outside price (6.2); the server gate E1 and the environment check X1
(v0 checks only the configured `environment`; production makes no key today, spec 1 part 2,
"API keys"); the 24 h share and the outside price on the page (E2); `client_id` resolution of
lost places (6.5 step 3: v0 cancels any open order it does not know); the ccxt class (C1 to C3);
the soak (C7); faucet claims (the operator claims by hand).

## 5. Checks (each fails before its code)

`python3 -m unittest discover -s tests` with no network: signing vectors of spec 1 part 2; the
quote maths; and the bot against an in-process fake exchange that checks signatures, nonces, the
20-a-second bucket, the band and rule 6: timer armed before the first place and re-armed on
cadence; leftovers cancelled before quoting; stale, missing and diverged prices pull; 429 waits;
an unknown refusal cancels all, never disarms, exits 3; caps never exceeded on a price walk;
no `self_trade` refusal; the stop file; logs without the secret.

`tests/e2e/maker_e2e.py` against a real exchange built from the timer branch (certification,
1 s seals): the bot quotes both sides; another account's buy fills against it; the bot re-quotes;
the bot is killed; after the deadline the exchange has cancelled its orders and holds its places.

## 6. Codex review round 1 (2026-12-04) and answers

`~/claude/fbx-next/design-review-2026-11-18/mm-codex1.txt`, six findings.

1. P1, quotes survive failed reads: fixed. The price is judged before orders are read, and the
   first failed step of an outage cancels all at once.
2. P1, a lost place answer: fixed. The outage's cancel-all takes it; if that fails too, the next
   step resends the same `client_id` (rule 2 returns the first answer) before any other place.
3. P2, a partly placed ladder churned: fixed. A cap or a known refusal ends the change; only a
   would-cross skip retries, and the 2 s wait holds even when a change fails part way.
4. P2, batch timing is the local clock, not a confirmed outcome: kept for v0, deferred. No public
   route serves outcomes yet (plan 1r slices B and C); the bot aligns to the UTC seal schedule
   (spec 1 rule 1) and changes at most every 2 s, and safety stops may cancel at once (owner,
   2026-11-30).
5. P2, the disclosure is off by default: by design. Turning it on is gate 2 in
   `deploy/README.md`, before the bot runs; the outside price beside ours (E2) is a gate too.
6. P3, shutdown resent cancel-all blind: fixed. One cancel-all (again only after a 429 or a
   `not_applied` refusal), then open orders are read before any other.

## 7. The operating profile (2026-12-29)

Sections 3 to 5 stand, except where this section says otherwise. It applies when `offsets_bp` is set.

**Why each order moves alone.** Rule 9 makes a lone aggressor pay its own limit, so whoever sees a
stale ask bids exactly that ask: a stale quote loses its distance past the fair price. An order
must therefore leave before the mid reaches it, and the exchange takes 2,000 new orders a day from
one account. Replayed over 14 days of one-minute Coinbase BTC-USD candles to 2026-12-28, one
ladder of 5, 15 and 40 bp needs a median of 2,528 to 5,067 orders a day. At 12, 25 and 50 bp with
`near_bp` 3, 6, 12 and `far_bp` three times the offset it needs a median of 807 and at most 1,486.
Coinbase's own BTC-USDT spread was about 7 bp, so its mid is not known more finely than that.

**Rules added.**

| Rule | Behaviour |
| --- | --- |
| Replace | An order whose distance from the mid leaves (`near`, `far`) is cancelled, then placed at its offset. The others keep their place. |
| Budget | A persisted allowance of 1,600 orders a day and 200 at once. When short, inner orders wait first; a threatened order is always cancelled. A place is paid for before it is sent. `too_many_orders` stops new orders for 30 minutes, restarts included. Amends do not count at the exchange, and are not used to pass a limit that protects its snapshots. |
| Fast move | 1% inside a minute: pull, wait two minutes. |
| Second source | Kraken's BTC-USDT mid within 0.5% and under 15 s old, or no quotes. |
| Inventory | The side that adds inventory moves away by up to 30 bp, then stops at 0.04 BTC. |
| Loss | Trading loss only: the day's starting coins are marked at today's price too. |
| Outage | Any 5xx is waited out for five minutes with the pull retried, then exit 3. |
| Faucet | One claim a UTC day when low, with no order open; the credit is neither profit nor inventory. |
| Dead man | `exchange` (default): no timer, no quotes. `host`: only with a written exception, only under the systemd unit, whose watchdog and `ExecStopPost` sweep cancel all. It does not cover loss of power or line. |
| Size | 0.017 BTC a side, over plan 1zl 6.3's 0.005 BTC: asked for on 2026-12-29 so several small users can trade. |

**Checks.** `tests/test_operating_profile.py`, one outcome a test. `--dry-run` runs the same bot on
paper from the live public prices.

**Codex review (2026-12-28, `gpt-6.3-astra`, read-only): ten findings, all reproduced and fixed**
(`tests/test_review_findings.py`). Queued cancels count against the inventory limit; the sweep
cancels before it reads, asks once for a queued cancel, and needs only the address and the key; an
outage that continues pulls again; an order is paid for before it is sent, and checked one by one;
a loss stop stays final on a full disk; the host gate needs a working notify socket; the
order-limit pause survives a restart.

## 8. Plan for inventory-aware operating quotes

This replaces section 7's ladder on the operator profile, including installed files with
`offsets_bp`. It keeps the price, loss, watchdog and stop gates of sections 3 and 7.

- Price. The [Hummingbot strategy documentation](https://hummingbot.org/strategies/v1-strategies/avellaneda-market-making/)
  and the [Avellaneda–Stoikov paper](https://math.nyu.edu/~avellane/HighFrequencyTrading.pdf)
  give the inventory adjustment and spread model. In units of the outside mid, set
  `q = 2 × BTC value / portfolio value − 1`, `v = max(0.005², Σ(log price change)² × 1 h / elapsed)`,
  `reservation = mid × (1 − q × γ × v)`, and
  `half-spread = mid × max(0.0012, γ × v / 2 + ln(1 + γ/κ) / γ)`.
  Use a 30-minute rolling sample, one price per five seconds, a one-hour risk horizon,
  `γ = 20` and fixed `κ = 1,000` until the exchange supplies public depth. Place one order per
  side around the reservation price, rounded outwards and at least one tick off the mid. Keep
  a 3 bp minimum distance on each side where the collar permits.
- Size. Each UTC hour budgets 2% of each asset held, in lots of BTC or affordable BTC.
  Normal quotes use up to 1% of the asset held, the unspent budget and at most six lots.
  At a 50/50 portfolio the model asks for four lots per side. The size tilts to one lot on
  the light side and six on the heavy side at a 25 percentage point imbalance. Fills consume
  the budget. With the budget spent, keep quoting one lot and move it 5 bp farther out for
  each additional observed fill, to the outer collar edge. The hourly state survives restart.
- Allowance. The normal order bucket earns 1,600 places per day with a 200-place burst.
  Pause discretionary changes as the bucket runs low. Reserve up to 200 further daily
  places for missing minimum quotes, with an absolute local cap of 1,800 places per UTC day.
  When out of places, retain safe resting orders and log the hold. A safety pull still takes
  precedence. A fill, queued cancel or API refusal can leave a temporary gap while the bot
  waits for the next eligible write. Funding below one exchange lot cannot back a quote.
- Funding. Try at the start of each UTC day and retry transient failures when low, respecting
  API retry times. A confirmed claim or `faucet_used` schedules the next UTC day. Keep orders
  resting during a claim. Credit the loss baseline from confirmed balance increases when order
  activity allows attribution. State lines show both balances and the next possible claim.
- Deploy. A systemd user timer fetches `main` every five minutes. Test a fresh checkout, publish
  the tested commit and restart the running bot. The active process and shutdown sweep use
  the same release. See `deploy/README.md` for the one-time setup.

Verify with `python3 -m unittest discover -s tests -v`. The acceptance example is a stale
buyer repeatedly filling the ask. The bid stays up, normal ask size falls to one lot as the
hourly budget is spent, and the ask moves out toward the collar.
