# Running the operator market maker on a home server

The bot is `python -m fbx_ccxt.maker` (plan 2, `specs/002-operator-maker-v0.md`). It runs on a
home server as a systemd user service, never on the exchange host. It uses the standard
library of Python 3.11 or later and needs nothing installed.

## Gates: it does not run on the pilot until all of these hold

1. The exchange's cancel-after timer is deployed (the owner's hard gate of 2026-11-30). On
   2026-12-29 it is not: `POST /v1/orders/cancel-after` answers 405, and with
   `dead_man = "exchange"` the bot refuses to quote (exit 2). Only the owner can accept the weaker
   gate below in its place.
2. The page says the operator's test orders are running.
3. The owner says go.

**The weaker gate, `dead_man = "host"`.** It needs `dead_man_exception`: who accepted it, and
when; the bot logs it at each start. systemd then does the timer's work: if the bot exits, crashes
or hangs for 120 s, the unit's `ExecStopPost` cancels every order and confirms none is left. It
uses the settings the bot started with, so a bad edit does not disable it. **It
does not cover a home server that loses power or its line**: the orders stay in the book until the
server is back, or until someone presses cancel all on the page. At most six lots (0.0006 BTC) a side rest.

## The key

- A **trade** key of one certification account that the operator uses for nothing else: on the
  page, API keys, scope `trade`. The page shows its id and secret once.
- It is **test money**. With it the bot can place and cancel orders, read the account and claim
  the faucet. It cannot withdraw. The bot refuses any `environment` but `certification` or `local`.
- Store it with the prompt below: it writes the file with mode 600 and keeps the secret off the
  screen and out of the shell's history. The bot refuses a key file others can read, and never
  logs the secret.
- If the key may have leaked, stop the bot first, then revoke the key: revoking cancels nothing.

## Install (as the user that will run it)

Set up a read-only remote usable by the maker user without a prompt. Replace
`<repository-url>` with the repository URL. Point the remote at the repository whose
`main` branch will deploy to this machine.

```sh
mkdir -p -m 700 ~/fbx-ccxt ~/.config/fbx-maker ~/.local/state/fbx-maker ~/.config/systemd/user
git clone --branch main --single-branch <repository-url> ~/fbx-ccxt-source
python3 -I ~/fbx-ccxt-source/deploy/maker-update.py ~/fbx-ccxt-source ~/fbx-ccxt
cd ~/fbx-ccxt/current
python3 -m fbx_ccxt.keyfile ~/.config/fbx-maker/key.json
sed "s#/home/fbxmaker#$HOME#" deploy/maker.example.toml > ~/.config/fbx-maker/maker.toml
cp deploy/fbx-maker.service deploy/fbx-maker-update.service deploy/fbx-maker-update.timer ~/.config/systemd/user/
python3 -m fbx_ccxt.maker --config ~/.config/fbx-maker/maker.toml --dry-run --seconds 300
loginctl enable-linger "$USER"
```

For an existing archive install, stop the old maker once before switching to the release
layout. Keep the existing key and `maker.toml`. Bootstrap the release and copy the three
units, then enable the maker and timer below. A file with the previous `offsets_bp` setting
uses the new inventory strategy automatically. Other unit-level changes still need a
one-time unit install and daemon reload.

The dry run reads public prices only and needs no key. The updater fetches `main` every
five minutes. It tests the exact commit in a clean release, switches `current` atomically
on success and restarts the maker if it was running. An unchanged commit or a failed test
leaves the active release alone. The stop sweep uses the checkout that started the bot.
Setup requires Git, tar and Python 3.11 or later. The bot and updater tests use the
standard library.

## Settings (`maker.example.toml`)

| Setting | Value | Why |
| --- | --- | --- |
| `inventory_quotes` | true | one inventory-aware order per side |
| `risk_gamma`, `risk_kappa` | 20, 1,000 | inventory risk aversion and fixed arrival sensitivity |
| `spread_floor_bp`, `fill_step_bp` | 12, 5 | minimum half-spread and widening step once an hourly budget is spent |
| `hourly_balance_bp` | 200 | normal trades can use 2% of each asset held at the start of the hour, then minimum lots quote farther out |
| `place_budget_day`, `place_budget_burst`, `reserve_places` | 1,600, 200, 200 | speed limit for normal orders and a reserve for missing minimum quotes. At 1,800 places, safe orders stay in place until the next UTC day |
| `loss_limit_usdt` | 300 | the day's trading loss, with held BTC marked at one price; over it the bot stays up in defensive mode until the UTC day ends: one lot a side, twice the gap, the inventory-adding side cut at `inventory_limit_lots` |
| `hard_loss_multiple` | 3 | over `loss_limit_usdt` times this (900): cancel all, exit 4, and no order until the next UTC day |
| `defensive_lots`, `defensive_spread_multiple` | 1, 2 | size and gap multiple in defensive mode |
| `defensive_far_spread_multiple`, `defensive_far_extra_lots` | 4, 10 | where the inventory-adding side is withdrawn, one lot rests this many times the normal half-spread from the mid (48 bp), for at most 10 lots past the bound; 0 lots withdraws the side |
| `jump_bp`, `_window_ms`, `_pause_ms` | 100, 60,000, 120,000 | a 1% move inside a minute pulls all for two minutes |
| `cross_url`, `cross_apart_bp` | Kraken, 50 | pull when Coinbase and Kraken are 0.5% apart, or Kraken is silent for 15 s |
| `divergence_stop_bp`, `_resume_bp` | 100, 50 | pull when our reference is 1% from the outside mid; back within 0.5% |
| `outside_max_age_ms` | 5,000 | pull on an outside price older than 5 s |
| `host_max_unavailable_ms` | 300,000 | wait out a deploy for five minutes, then exit 3 |
| `faucet` | true | claim at the start of each UTC day and retry sooner when a balance is low |

The bot refuses to start on a setting outside its checks (exit 2).

## Start, stop, restart

```sh
systemctl --user daemon-reload
systemctl --user enable --now fbx-maker.service fbx-maker-update.timer
systemctl --user stop fbx-maker
touch ~/.local/state/fbx-maker/STOP
cd ~/fbx-ccxt/current && python3 -m fbx_ccxt.maker --config ~/.config/fbx-maker/maker.toml --sweep
```

- A changed `maker.toml` takes effect at the next start.
- `stop` cancels all, waits until none is open and exits 0. The `STOP` file does the same within
  seconds and keeps the bot from quoting until you delete it.
- `--sweep` cancels all by hand and confirms it. It works while the bot is down.
- **Restarts.** Failure restarts after cleanup start at 15 s and back off to 60 s. The unit allows
  at most 30 starts per day. Exit 4 restarts into the hard loss hold until the next UTC day.
  Exits 0 and 2 stay stopped. If the start limit is hit, read the log, run
  `systemctl --user reset-failed fbx-maker`, and start it by hand. Install updated unit files with
  the one-time unit copy and `systemctl --user daemon-reload`.
- **Clock.** A signed request refused with 401 `timestamp` gets two freshly signed retries. After
  three refusals the log includes the skew in seconds from the exchange's public Date header.
  Skew outside ±5 s stops the bot with exit 5 and `clock skew of N s`.
- **Status**: `python3 -m fbx_ccxt.maker --config ~/.config/fbx-maker/maker.toml --status` prints
  `quoting normally`, `defensive since <UTC time>` or `stopped since <UTC time>`; exit 0, 10, 11, and 12
  for no state today. It prints `stopped` when the bot is down or `stale since <UTC time>` when the
  live bot last published status over 120 s ago. Both exit 13. The bot holds a lock on the
  `day.json.status` file next to its day ledger. The log line `mode` marks every mode change.

## Each day

```sh
systemctl --user status fbx-maker
systemctl --user list-timers fbx-maker-update.timer
journalctl --user -u fbx-maker-update.service --since today
journalctl --user -u fbx-maker --since today -o cat | grep -E '"event": "(stopping|stopped|mode|not_swept|paused|resumed|place_hold|budget_wait|place_refused|state|day_end)"'
journalctl --user -u fbx-maker --since today -o cat | grep -c '"event": "fill_seen"'
chronyc tracking
cat ~/.local/state/fbx-maker/day.json
```

- The service is `active (running)`, or stopped for a reason you know.
- No `stopping` with exit 3 or 4 you have not looked at; `pull` and `paused` lines name their
  reason (`outside_stale`, `divergence`, `no_reference`).
- The clock is synchronised (signing allows 5 s).
- `day.json` has today's starting equity and BTC; the page shows the account's balance.
- The hourly `state` line and the `day_end` line give orders, fills, balances, loss, the order allowance and the next faucet claim time in UTC milliseconds.

## House agents: Momentum and Mean reverter

Two small agents that give the pilot's league opponents beside the market maker (plan 3,
`specs/003-house-agents-v0.md`). They are the operator's, on test money, each with its own account and
trade key, and each runs as its own systemd user unit from its own release tree. They use the same
checkout, updater and unit pattern as the maker above. Replace `<name>` with `momentum` or `reverter`
below; every `~/.config/fbx-<name>/` path is per agent.

**What each does** (this text is also the public description).

- **Momentum** follows the price. Once a minute it compares the outside BTC price with the price 10
  minutes ago. If it moved more than 0.30 percent, it sends one small order (1 to 3 lots, bigger for
  bigger moves) in the direction of the move, priced 0.20 percent through the exchange's reference, so
  it fills at once or not at all. Otherwise it does nothing. It holds at most 10 lots, sends at most
  16 orders a day and stops for the day if it loses 25 USDT.
- **Mean reverter** bets on swings. It rests one small bid and one small ask 0.50 percent either side
  of the reference, about four times wider than the market maker, so it trades only when the price
  swings hard. When it holds BTC it moves its sell quote closer, and when it is short its buy quote, so
  it drifts back to zero. It holds at most 6 lots, trades at most 24 lots a day and stops for the day
  if it loses 25 USDT.

**Size.** At 49,400 USDT a BTC, the most they can trade is 237 USDT (Momentum) plus 119 USDT (Mean
reverter) a day; the maker trades about 6,050 USDT a day. Spec 3 section 3 has the arithmetic.

## Install an agent (momentum or reverter)

Do these as the user that runs the maker. Nothing here touches `~/fbx-ccxt`, `~/fbx-ccxt-source` or
`~/.config/fbx-maker`. The account and its trade key come first (section "Label it as the operator's").

```sh
mkdir -p -m 700 ~/fbx-<name> ~/.config/fbx-<name> ~/.local/state/fbx-<name> ~/.config/systemd/user
git clone --branch main --single-branch <repository-url> ~/fbx-<name>-source
FBX_SERVICE=fbx-<name>.service python3 -I ~/fbx-<name>-source/deploy/maker-update.py ~/fbx-<name>-source ~/fbx-<name>
cd ~/fbx-<name>/current
python3 -m fbx_ccxt.keyfile ~/.config/fbx-<name>/key.json
sed "s#/home/fbxmaker#$HOME#" deploy/<name>.example.toml > ~/.config/fbx-<name>/<name>.toml
cp deploy/fbx-<name>.service deploy/fbx-<name>-update.service deploy/fbx-<name>-update.timer ~/.config/systemd/user/
python3 -m fbx_ccxt.house <name> --config ~/.config/fbx-<name>/<name>.toml --dry-run --seconds 300
systemctl --user daemon-reload
systemctl --user enable --now fbx-<name>.service fbx-<name>-update.timer
```

The updater tests the candidate release with `FBX_SERVICE` unset. After a passing test run it switches
`current` and uses `FBX_SERVICE` to restart the configured unit if it is running. If an installed
agent's old updater fails its tests because of this variable, run
`git -C ~/fbx-<name>-source pull --ff-only origin main` and repeat the updater command from the install
steps above once to activate the fix.

- The dry run reads public prices only, needs no key, and prints each order it would send as a
  `would_place` line. Momentum prints nothing for its first 10 minutes while it gathers prices.
- The settings are in `deploy/<name>.example.toml`; the bot refuses a setting outside its caps (exit 2).
  Each agent has its own `seed`; keep them different so they do not act in the same batch.
- **Stop**: `systemctl --user stop fbx-<name>`, or `touch ~/.local/state/fbx-<name>/STOP`. Both cancel
  all and exit 0. By hand: `cd ~/fbx-<name>/current && python3 -m fbx_ccxt.house <name> --config ~/.config/fbx-<name>/<name>.toml --sweep`.
- **Status**: `python3 -m fbx_ccxt.house <name> --config ~/.config/fbx-<name>/<name>.toml --status` prints
  `active` or `stopped since <UTC time>` (loss limit passed; trading again at the next UTC day); exit 0, 11, 12
  for no state today. As with the maker, a stopped process or status older than 120 s exits 13.
- **Restarts.** Both agents share the maker's timestamp retries, clock-skew exit 5 and 15–60 s
  stepped restart delay after cleanup. The limit is 30 starts per day. Exit 2 stays stopped.
- **Each day**: `journalctl --user -u fbx-<name> --since today -o cat | grep -E '"event": "(placed|skip|loss_stop|error|public_name_failed|stopping)"'`
  and `cat ~/.local/state/fbx-<name>/day.json`. The days' orders, traded lots and start of day are there.

## Label it as the operator's

At startup the agent uses its trade key to set both its league alias and its leaderboard name from
`public_name`, which defaults to `house-momentum` or `house-reverter`. The exchange accepts 3 to 20
letters, digits or dashes for the name. The agent reads `GET /v1/leaderboard/me` and only sends
`POST /v1/leaderboard/me` when the name differs. It registers the league alias with
`POST /v1/account/agent` on each start. If a naming request is refused, the agent logs one
`public_name_failed` line for that failure and continues trading.

The league and leaderboard show an account as the operator's (`operator: true`, listed apart, never
ranked) when its row in the exchange's identity database, table `leaderboard_profile`, has
`operator = true` (fbx-exchange `specs/001zzj-leaderboard.md`). There is no API for it; the exchange
ignores the mark on a guest account, so each agent needs a normal account (verified email,
authenticator). The operator does, once per agent:

1. Sign up a normal account on the page and make a `trade` key (API keys). Store it with the
   `python3 -m fbx_ccxt.keyfile` prompt above.
2. Set `UPDATE leaderboard_profile SET operator = true WHERE account = '<account id>'` in the
   identity database.
3. After the agent starts, check `GET /v1/leaderboard?period=week` for its configured name in the
   `operator` list.

The weekly challenge takes the operator account with the lowest account id as "the bot". Compare the
three account ids first so the maker stays that account.
