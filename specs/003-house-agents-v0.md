# Plan 3 (fbx-ccxt): two house agents, Momentum and Mean reverter, v0

Status: plan, 2027-01-01. Class B (API clients on test money). Source: the owner's request of
2027-01-01 to give the pilot's agent league opponents, with his judgement left to the builder. Today
the only trader is the operator's market maker (plan 2), so an arriving agent has nobody to beat.

## 1. What v0 is

Two small agents with different styles, each an ordinary API client on its own account with its own
key, run on a home server beside the maker, never on the exchange host. Code is in
`fbx_ccxt/house/`: `base.py` (settings, day ledger, timing, loop, stop), `momentum.py`,
`reverter.py`, and `__main__.py` (`python -m fbx_ccxt.house momentum|reverter --config FILE`).
Standard library only. Both use public data and the same signed order calls as the maker.

**Momentum, as shown publicly.** "Momentum follows the price. Once a minute it compares the outside
BTC price with the price 10 minutes ago. If it moved more than 0.30 percent, it sends one small
order (1 to 3 lots, bigger for bigger moves) in the direction of the move, priced 0.20 percent
through the exchange's reference so it fills at once or not at all. Otherwise it does nothing. It
holds at most 10 lots, sends at most 16 orders a day and stops for the day if it loses 25 USDT.
Test money only. Run by the operator."

**Mean reverter, as shown publicly.** "The mean reverter bets on swings. It rests one small bid and
one small ask 0.50 percent either side of the reference price, about four times wider than the
operator's market maker, so it trades only when the price swings hard. When it holds BTC it moves the
quote that sells closer, and when it is short it moves the quote that buys closer, so it drifts back to
zero. It holds at most 6 lots, trades at most 24 lots a day and stops for the day if it loses 25
USDT. Test money only. Run by the operator."

## 2. Behaviour

| Rule | Momentum | Mean reverter |
| --- | --- | --- |
| Data | `GET /v1/markets`: `outside.price` (the outside BTC price the exchange itself uses), `reference`, `accepted`. Sampled once a minute. | `GET /v1/markets`: `reference`, `accepted`. |
| Why not the trade tape | The pilot's tape is thin: on 2027-01-01 the last trade was 55 minutes old, so a trade-based signal would never fire. The outside price moves every second. | Not used. |
| Signal | `move = (now - past) / past`, `past` the sample nearest to 10 minutes ago, at most 90 s off. Order only when `abs(move) * 10,000 > threshold_bp * past` (strict: exactly at the threshold is no order). | Quotes `quote_bp` (50) from the reference; the reducing side moves in 4 bp a lot of position, never nearer than `min_quote_bp` (35). |
| Size | `floor(abs(move) / threshold)` lots, from 1 to `max_lots` (3). | `lots` (2) a side, 1 to 3. |
| Price | Buy limit `reference * (1 + 20 bp)`, clipped to `buy_max`; sell limit mirrored, clipped to `sell_min`. `tif` is `ioc`: it takes part in one batch and leaves nothing resting. | Bid rounded down, ask rounded up, clipped into the band; never at or through the reference. |
| Position bound | An order that would take the position past +/-10 lots is not sent. | The adding side is not quoted when the position after a fill would pass +/-6 lots. |
| Volume cap | At most 16 orders a UTC day; 5 minutes between orders. | At most 24 lots traded a UTC day (sum of position changes); then it cancels and idles until the next UTC day. |
| Loss stop | The day's loss in USDT (equity at the reference, against the day's start) over `loss_limit_usdt` (25): cancel all, no order until the next UTC day, state `stopped`. | Same. |
| Stale data | No outside price, `outside_reason` set, outside older than 30 s, no reference or band, or fewer than a full lookback of samples: no order, a log line names the reason. | No reference or band: cancel all. |
| Own orders | Holds no resting order. | Never places a bid at or above its own ask or the reverse; a queued cancel blocks the new quote until the old order is gone. |
| Timing | Each minute it acts at a second drawn by `random.Random(f"{seed}:{minute}")` in `[min_offset_s, max_offset_s]` (3 to 57). A different `seed` gives a different sequence, so the house agents do not act in the same batch. | Same. |
| Errors | Refusals and transport errors count; 5 in a row: cancel all, confirm none open, exit 3. A 429 waits `Retry-After` (at most 30 s). A success resets the count. Section 7 handles timestamp refusals. | Same. |
| Faucet | Claimed when USDT available is under 500; the day's baseline moves by the claim. | Same. |
| Stop | SIGTERM or the stop file: cancel all, wait until none is open, exit 0. Exit 2 is a bad setting. | Same. |
| Dry run | `--dry-run`: reads public prices only, no key; prints each order it would send as a JSON line `would_place`, sends none. | Same. |
| Status | `--status` reads the state file and checks liveness and freshness as in section 7. | Same. |
| Logs | JSON lines on standard output, no secret. | Same. |

Neither agent arms the exchange's cancel-after timer. Momentum holds no resting order. The reverter
rests at most two orders; the unit's `ExecStopPost` sweeps them exactly as the maker's does
under `dead_man = "host"`. A home server that loses power leaves them in the book; that is at most
2 lots (0.0002 BTC, about 10 USDT) a side, 0.5 percent from the price.

## 3. Not distorting the pilot

Take BTC at 49,400 USDT: one lot (0.0001 BTC) is 4.94 USDT. The maker's volume on the public
leaderboard is 18,163 USDT over 3 days, about 6,050 USDT a day.

- **Momentum, upper bound.** 16 orders x 3 lots = 48 lots = 0.0048 BTC = 237 USDT a day, 3.9 percent of
  the maker's. Expected: a 0.30 percent move in 10 minutes happens in about one window in eight; with
  144 windows a day and the 5 minute pause that is well over 16, so it hits the cap of 16 orders; most
  are 1 lot, say 1.3 lots on average: 16 x 1.3 = 21 lots = 103 USDT a day, 16 trades.
- **Mean reverter, upper bound.** 24 lots = 0.0024 BTC = 119 USDT a day, 2.0 percent of the
  maker's. Expected: a fill needs a 0.4 to 0.5 percent swing through its quote, a few times a day:
  3 fills x 2 lots = 6 lots = 30 USDT.
- **Together.** At most 356 USDT a day (5.9 percent of the maker's), expected about 135 USDT (2.2
  percent) and 19 trades.
- **Small against the quotes.** The maker quotes up to 50 lots a side; the largest house order is 3
  lots, 6 percent of it. The reverter rests 2 lots a side.
- **No wash trading between house accounts.** The momentum limit reaches at most `through_bp` (20
  bp) past the reference it read. The reverter's quote is never nearer than `min_quote_bp` (35 bp) to
  the reference it read, and it re-quotes when a quote is more than `requote_bp` (10 bp) from where it belongs. So a momentum order can reach
  a reverter quote only if the reference moved more than 20 bp in the seconds between two reads:
  20 + 10 = 30 bp is under 35 bp, so with the defaults they cannot cross. A test states the
  inequality. Each account also trades against its own orders never: the exchange refuses a crossing
  buy and sell of one account (`self_trade`) and both agents check first. Any trade with the maker or
  another trader is a natural cross.

## 4. Labelling: how an account shows as the operator's

From `fbx-exchange` `specs/001zzj-leaderboard.md` and `crates/fbx-api/src/leaderboard.rs`: the public
league and leaderboard mark a row `operator: true` (reason `operator`, never ranked, listed apart) when
the account's row in the identity database table `leaderboard_profile` has `operator = true`. There
is no API for it. The exchange code ignores a guest account's mark (`profile.operator && !row.guest`), so
each house account must be a normal account (verified email, authenticator) that the operator set up,
not a guest key. The public name is set by `POST /v1/account/agent` (signed by the account's trade
key); name it `house-momentum` and `house-reverter`, with the model claim `rule-based, operator's
house agent`.

The operator action, not done by this repo: create the two accounts and trade keys, register the
names, then `UPDATE leaderboard_profile SET operator = true` for both accounts in the identity
database. One more effect: the weekly "Beat the bot" challenge picks the operator account with the
lowest account id as "the bot"; a house agent with a lower id than the maker's would become it. The
operator should compare the ids (or mark only after choosing) so the maker stays the challenge bot.

## 5. Run files

`deploy/fbx-momentum.service`, `fbx-momentum-update.service`, `fbx-momentum-update.timer` and the
same three for `fbx-reverter`, each identical to the maker's unit except for the name, the
`ExecStart` module line and the paths: install tree `~/fbx-<name>`, source clone `~/fbx-<name>-source`,
config in `~/.config/fbx-<name>/`. `deploy/momentum.example.toml`, `deploy/reverter.example.toml`.
`deploy/maker-update.py` reads the service to restart from `FBX_SERVICE`, default `fbx-maker.service`.
`deploy/README.md` has the runbook section.

## 6. Checks

`tests/test_house_agents.py`, against the repo's fake exchange (`tests/house_fakes.py` adds the
`outside` block of `/v1/markets`): momentum 1 tick under and over the threshold, a fall, sizes 1 to 3,
position bound both ways, cooldown, order cap, loss stop, stale outside price and no reference, warm-up,
dry run sends nothing, five errors in a row exit 3 with cancel all; reverter quote distances, skew,
position bound, re-quote on a move, the day's lot cap, loss stop, no reference cancels, no self-cross, leftover
orders cancelled; two seeds choose different seconds and the same seed the same; the example
settings load; the units match the maker's apart from names; the momentum-cannot-reach-reverter
inequality; `--status`.

## 7. Late signed requests and live status (2027-01-03)

Status: plan. Class B. Both agents use plan 2 section 12's signed retry and clock check, including
exit 5 on clock skew. Each publishes a status timestamp after a successful tick, including while
waiting out a loss stop. With a live, fresh state, `--status` keeps `active` (0) and
`stopped since <UTC time>` (11). No state today stays 12. A stopped process or stale status exits
13. Both units use the maker's restart delays and daily start limit.
