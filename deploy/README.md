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
server is back, or until someone presses cancel all on the page. At most 0.017 BTC a side rests.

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

```sh
mkdir -p -m 700 ~/fbx-ccxt ~/.config/fbx-maker ~/.local/state/fbx-maker ~/.config/systemd/user
git -C <your fbx-ccxt checkout> archive <reviewed commit> | tar -x -C ~/fbx-ccxt
cd ~/fbx-ccxt && python3 -m fbx_ccxt.keyfile ~/.config/fbx-maker/key.json
sed "s#/home/fbxmaker#$HOME#" deploy/maker.example.toml > ~/.config/fbx-maker/maker.toml
cp deploy/fbx-maker.service ~/.config/systemd/user/
python3 -m fbx_ccxt.maker --config ~/.config/fbx-maker/maker.toml --dry-run --seconds 300
loginctl enable-linger "$USER"
```

It needs Python 3.11 or later and nothing else. The dry run reads public prices only, no key.

## Settings (`maker.example.toml`)

| Setting | Value | Why |
| --- | --- | --- |
| `offsets_bp`, `sizes_lots` | 12, 25, 50; 20, 50, 100 | 0.002, 0.005 and 0.01 BTC a side at 0.12%, 0.25% and 0.5% from the outside mid |
| `near_bp`, `far_bp` | 3, 6, 12; 36, 75, 150 | an order is replaced alone, when the mid comes this near or goes this far |
| `refill_pct` | 50 | an order is renewed once half of it is filled |
| `place_budget_day`, `_burst` | 1,600, 200 | the exchange takes 2,000 new orders a day from one account; the inner orders wait first |
| `skew_bp`, `inventory_limit_lots` | 30, 400 | a side that adds inventory moves away, and stops at 0.04 BTC from the day's start |
| `loss_limit_usdt` | 300 | the day's trading loss, with held BTC marked at one price; over it, exit 4 |
| `jump_bp`, `_window_ms`, `_pause_ms` | 100, 60,000, 120,000 | a 1% move inside a minute pulls all for two minutes |
| `cross_url`, `cross_apart_bp` | Kraken, 50 | pull when Coinbase and Kraken are 0.5% apart, or Kraken is silent for 15 s |
| `divergence_stop_bp`, `_resume_bp` | 100, 50 | pull when our reference is 1% from the outside mid; back within 0.5% |
| `outside_max_age_ms` | 5,000 | pull on an outside price older than 5 s |
| `host_max_unavailable_ms` | 300,000 | wait out a deploy for five minutes, then exit 3 |
| `faucet` | true | claim once a UTC day when a balance is under twice one side's quotes |

The bot refuses to start on a setting outside its checks (exit 2).

## Start, stop, restart

```sh
systemctl --user daemon-reload && systemctl --user enable --now fbx-maker
systemctl --user stop fbx-maker
touch ~/.local/state/fbx-maker/STOP
cd ~/fbx-ccxt && python3 -m fbx_ccxt.maker --config ~/.config/fbx-maker/maker.toml --sweep
```

- A changed `maker.toml` takes effect at the next start.
- `stop` cancels all, waits until none is open and exits 0. The `STOP` file does the same within
  seconds and keeps the bot from quoting until you delete it.
- `--sweep` cancels all by hand and confirms it. It works while the bot is down.
- **Restarts**: exit 3 restarts after 60 s, rising to 15 minutes, at most 30 starts a day. Exits 0,
  2 and 4 never restart. After that, read the log, `systemctl --user reset-failed fbx-maker`, and
  start it by hand.

## Each day

```sh
systemctl --user status fbx-maker
journalctl --user -u fbx-maker --since today -o cat | grep -E '"event": "(stopping|stopped|not_swept|paused|resumed|place_hold|budget_wait|place_refused|state|day_end)"'
journalctl --user -u fbx-maker --since today -o cat | grep -c '"event": "fill_seen"'
chronyc tracking
cat ~/.local/state/fbx-maker/day.json
```

- The service is `active (running)`, or stopped for a reason you know.
- No `stopping` with exit 3 or 4 you have not looked at; `pull` and `paused` lines name their
  reason (`outside_stale`, `divergence`, `no_reference`).
- The clock is synchronised (signing allows 5 s).
- `day.json` has today's starting equity and BTC; the page shows the account's balance.
- The hourly `state` line and the `day_end` line give the day's orders, fills, inventory and loss.
