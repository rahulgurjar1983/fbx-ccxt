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
| Loss | The day's trading loss (section 7, section 9) over `loss_limit_usdt`: the legacy ladder stops (exit 4); the operator profile goes defensive (section 9) and stops only at the hard limit. |
| Rate | 4 signed requests a second, burst 4 (the account allows 20 a second). A 429 waits `Retry-After` (else 2^n s, at most 30 s); 5 in a row: stop. |
| Timer | Armed (`timer_ms` 30,000) before the first order; re-armed every 10 s; a lost answer resends the same `op`; stop when the committed deadline is under 10 s away (the store may take `LOOKUP_BOUND` 2.5 s to answer). |
| Start | Arm the timer, cancel leftovers, wait until none is open, then quote. |
| Stop | Stop file or SIGTERM: cancel all, wait until none is open, exit 0. Any error it does not understand: the same, exit 3. The timer is never disarmed. |
| Logs | JSON lines on standard output, no secret, no header. |

**Minimum spread.** The exchange prices a fill on a resting quote by one of two rules, and this
bot is built to be safe under both (section 10 derives the difference). Today (rule 9 step 2) the
resting quote gets the taker's limit. At the planned switch it becomes second price: the taker pays
the best competing bid it beat, never less than the quote (for a taker sell, the best competing ask,
never more than the quote). Either way a fill on a quote at price `Q` trades at `Q` or better for
the bot, so a stale quote costs at most its distance past the new fair price, never more. Two things
bound that distance. (1) `w` must exceed the re-quote threshold (checked at load: `half_spread_bp >
requote_bp`), so between re-quotes a quote stays on its side of `m`; a move past it is the
off-market stop. (2) Rule 6 refuses an account's crossing buy and sell, and a sealed order's
cancel is queued to the outcome; a re-centred bid `m'(1 - w)` crosses the old ask `m(1 + w)` only
if `m'/m > (1 + w)/(1 - w)`, about `1 + 2w` (1% at `w` = 0.5%), and the bot checks every new order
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
| Loss | Trading loss only: the day's starting coins are marked at today's price too. Over the limit, section 9 applies. |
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

## 9. The daily loss limit leaves the book two-sided (2027-01-01)

Class A for the stop logic (a risk limit), B for the rest. Applies to the operator profile
(`inventory_quotes` or `offsets_bp`). The legacy ladder keeps its single stop.

**What happened.** On 2026-12-31 at 16:07 UTC the day's loss passed 300 USDT (305.293001). The bot
cancelled everything and exited 4. The unit never restarted exit 4 (`RestartPreventExitStatus=2 4`),
so the book had no two-sided quotes for six hours while visitors arrived. The owner's instruction
is "always be putting bids and asks ... keep it risk averse", so a loss limit may shrink the
risk; it may not remove the book.

**How the loss is measured (unchanged).** `Maker.loss_micro`: the UTC day's starting USDT and BTC
(`day.json`, written at the first step of the UTC day, raised by a confirmed faucet claim) valued at
the current outside mid, minus the held USDT and BTC (available plus reserved) valued at the same
mid. That is the cash paid out and fees, plus the BTC bought or sold today at today's mid. The
starting coins' own price change cancels out. Faucet credits are not profit. It is a mark-to-market
of today's trades, not realised-only.

**The consequence, two limits.**

| Limit | Value | Consequence |
| --- | --- | --- |
| Soft: `loss_limit_usdt` | 300 | Defensive mode until the UTC day ends. Latched: a recovery inside the day does not undo it. |
| Hard: `loss_limit_usdt * hard_loss_multiple` | 300 * 3 = 900 | Cancel all, exit 4, stay stopped until the UTC day ends. |

**Defensive mode (numbers).** One order a side, the same price checks, collar, caps, outside-price
pulls, jump pause, order budget and dead-man gate as normal quoting.

- Size: `defensive_lots` = 1 lot (0.0001 BTC, about US$5) a side. The hourly budget does not apply.
- Gap: half-spread of `defensive_spread_multiple` = 2 times the normal half-spread (so at least
  24 bp from the mid where normal is 12 bp), still clipped into the collar.
- Inventory: measured as BTC held minus the day's starting BTC. Inside `inventory_limit_lots`
  (400, 0.04 BTC) the side that adds inventory sits a further `spread_floor_bp` times
  `|inventory| / limit` farther out (up to 12 bp); at or beyond the limit that side is not quoted at
  the defensive gap: section 11 keeps one far lot there so the book stays two-sided. With zero
  inventory both sides quote at the plain defensive gap.
- No new risk: one fill moves inventory by at most 1 lot, and the adding side stops at the bound.
  From 300 to 900 USDT of further loss at that size and bound needs a 30% price move on 0.04 BTC.

**Hard stop.** Over 900: the bot logs `stopping` (exit 4, with the hard limit), cancels all and
exits. The day's `stopped_since_ms` is saved. The unit restarts exit 4 (only exit 2, a bad config,
is never restarted). A start that finds today's hard stop makes no request that can open an order:
it waits, beating the watchdog and honouring the stop file, and logs `mode` `stopped`; at the next
UTC day it logs `mode` `normal` and starts quoting. One restart, not a loop: the 30-starts-a-day
limit is not used up. Exit 3 restarts as before.

**Visibility.** Each change is one JSON line, event `mode`, with `mode` (`defensive`, `stopped`,
`normal`), the reason, since, the loss and both limits. A restart in defensive mode logs it again.
The `state` and `day_end` lines carry `mode` and `mode_since_ms`. `python3 -m fbx_ccxt.maker --config
FILE --status` reads `day.json` and prints one line, `quoting normally`, `defensive since <UTC
time>` or `stopped since <UTC time>`, with exit code 0, 10 or 11; 12 means no state for today.
Section 12 adds the process and freshness checks.

**Rollover.** A new UTC day makes a new day record (loss baseline from the new day's balances), so
normal quoting returns by itself in a running bot, with a `mode` `normal` line.

**Stale cheap ask.** A resting ask of another account below the outside mid (3,566 lots at
49,450.37 against a mid of about 49,612) is hit by the bot's bids as a taker. Buying below the mid
is cheap inventory, and the loss measure books it as a gain at once. Decision: fine in normal mode
(the hourly budget, 2% of the USDT held, and the reservation skew already bound it); but inventory
it adds is real exposure, so in defensive mode the 400-lot bound caps it: the bot's bid is removed
at the bound and the ask side remains. Under second price the bot pays at least that ask's price
and at most its own bid, never more than today.

**Real money.** The soft limit should be what the owner can lose in a day without a decision, the
hard multiple 2, and the defensive size unchanged. The hard stop is never removed or set to a
multiple under 1 (rejected at load); the exit code and the sweep stay as they are.

**Checks.** `tests/test_defensive_mode.py`: loss over the limit leaves two-sided one-lot quotes at the
stated gap; inventory at the bound quotes only the reducing side; the hard limit stops and a
restart stays stopped, then recovers at the UTC rollover; defensive mode rolls back at the UTC day;
the stale cheap ask is capped at the bound; `--status` output; the unit restarts exit 4.

## 10. Second price: what it does to the bot (2027-01-01)

Let `Q` be the resting quote's price, `L` the taker's limit, `F` the fair price (outside mid) at the
fill, and for a taker buy `c` the best competing bid the taker beat (none: `c` = 0).

- Today: bot's fill price `p = L`, where `Q <= L`.
- Second price: `p = max(Q, c)`, and `c < L` because the taker beat it, so `Q <= p <= L`.

**Maker income per fill (an ask).** `p - F`. Second price never pays the bot more than today, and
never less than `Q - F`. They are equal when the taker bids exactly `Q`, which is what a taker that sees
the ask does (section 7). The difference is only the surplus a generous taker left, up to the
collar. The bot's income plan therefore counts `Q - F`, at least the half-spread (12 bp normal, 24 bp
defensive), and nothing for overshoot. Mirror for bids.

**Stale-quote loss bound.** A stale ask is hit after `F` rose to `F' > Q`. The loss is `F' - p`.
Both rules give `p >= Q`, so the bound is `F' - Q` under both, the distance past the new fair price,
which section 3's re-quote and off-market rules keep small. Second price makes `p = Q` the usual
case when no other bid competes, so the expected loss per stale hit is the bound more often than
today; the bound itself does not move.

**The bot as a taker (its bid on a stale ask).** Today it pays its own limit `L`. Under second price
it pays `max(Q_ask, c)`, at most `L`. For the stale ask at 49,450.37 it pays at least 49,450.37 and
at most its bid: never worse than today.

**Check.** `tests/test_defensive_mode.py` fills the bot's ask under both rules (a stub of each) and
asserts the loss measure never exceeds `(F' - Q)` times the lots, and that under second price it is
never lower than under today's rule.

## 11. The withdrawn side keeps one far lot (2027-01-01)

Class A for the quote logic (it adds a resting order in a risk mode), B for the rest. Owner approved
2027-01-01. Applies to defensive mode only; the hard stop of section 9 is unchanged and still
cancels everything.

**What happened.** Long past the bound, section 9 withdrew the bid, so on the pilot a visiting agent
saw asks and no bids. A one-sided book is not a market.

**Change.** On the side that adds inventory, at or beyond `inventory_limit_lots`, the bot rests ONE
order instead of none:

- Size: 1 lot (0.0001 BTC, the exchange minimum, about US$5). Not a setting.
- Distance: `defensive_far_spread_multiple` times the normal half-spread from the outside mid. Default
  4, so 4 * 12 bp = 48 bp where normal is 12 bp (twice the defensive gap of 24 bp). Clipped into the
  collar exactly like every other quote: a bid never above `buy_max` and never below the collar edge,
  an ask never below `sell_min` and never above its edge, and always at least 1 tick off the mid.
- Cap: the far lot is quoted only while the inventory that adds is under the bound plus
  `defensive_far_extra_lots` (default 10 lots, 0.001 BTC). Past that the side is withdrawn as in
  section 9. Setting it to 0 restores section 9 exactly.
- A resting order on that side nearer than the far price is cancelled with reason `inventory_bound`
  and the far lot is placed in its place. The far order follows the mid by the normal re-quote rules.
- Absent keys take the defaults. Load refuses a multiple under `defensive_spread_multiple` or over 20,
  and extra lots under 0 or over 50.

**Worst-case extra loss per day.** Let `P` be the BTC price, `lot` = 0.0001 BTC, `n` =
`defensive_far_extra_lots` = 10, `w` = 48 bp = 0.0048, `X` the fall in the price after the fills.

- Extra inventory at most `n * lot` = 10 * 0.0001 = 0.001 BTC (at `P` = 50,000: 50 USDT of BTC).
- A far fill is bought `w` under the mid, so the loss is `n * lot * P * (X - w)` = 0.001 * 50,000 *
  (X - 0.0048) = 50 * (X - 0.0048) USDT.
- A 10% fall: 50 * 0.0952 = 4.76 USDT. The 30% fall of section 9: 50 * 0.2952 = 14.76 USDT.
- The ceiling, price to zero (X = 1): 50 * 0.9952 = 49.76 USDT, under 50 USDT, 5.5% of the 900 USDT
  hard limit. The short side is the mirror: the rise is unbounded, so the tested bound is the
  hard limit, which still cancels everything; at a 100% rise the same 50 * (1 - 0.0048) = 49.76
  USDT.
- The day's baseline resets at the UTC day, so the bound is per day.

**Checks.** `tests/test_defensive_far_order.py`: long and short at the bound keep a two-sided book
with one lot at 48 bp on the adding side; a nearer resting order is replaced; the distance key moves
the price; the cap of extra lots withdraws the side; 0 extra lots restores section 9; the collar
clips the price; absent keys equal the defaults; the example settings state the keys; load refuses
bad values; the hard stop still cancels the far order.

## 12. Late signed requests and live status (2027-01-03)

Status: plan. Class B. A late signed request on the pilot stopped a healthy maker and left the
book waiting for the service's accumulated restart delay.

**Signed requests.** On 401 `timestamp`, retry twice through the signed rate budget. Sign the same
request body with the current time and a new nonce. The [pilot API docs](https://pilot.fbatchex.com/docs.md)
give a 5 s window and say that a repeated order with the same `client_id` returns its original
answer. After three refusals, read the public `GET /v1/markets` Date and log exchange minus local
time in whole seconds, using the local midpoint of the request. Stop with exit 5 and
`clock skew of N s` when the absolute difference exceeds 5 s. Within the window, or if Date
is unavailable, leave the refused operation and continue. Keep the cancel-after margin check
when a timer re-arm cannot be confirmed.

**Status.** The live bot holds a local [flock](https://docs.python.org/3/library/fcntl.html#fcntl.flock)
next to its day file and publishes a status timestamp
at most once a minute after a successful quote cycle or while waiting out a hard loss stop. An
unheld lock means `stopped`. A status timestamp over 120 s old means `stale since <UTC time>`.
Both exit 13. A live bot without state for today still exits 12. The live day modes keep exits
0, 10 and 11.

**Restarts.** The [systemd.service manual](https://www.freedesktop.org/software/systemd/man/255/systemd.service.html)
documents stepped restarts on systemd 255. Keep five exponential steps and the 30-start daily
limit. Set the first delay to 15 s and cap it at 60 s after cleanup. The cap applies even with an
accumulated counter and requires only directives supported on systemd 255.

**Checks.** `python3 -m unittest discover -s tests -p test_timestamp_status.py -v` checks one order,
fresh signing, the bounded retries and Date probe, the clock-skew stop, stale and stopped status,
and the three service files.
