# Running the operator market maker on a home server

The bot is `python -m fbx_ccxt.maker` (plan 2, `specs/002-operator-maker-v0.md`). It runs on a
home server as a systemd user service, never on the exchange host. It uses the standard
library of Python 3.11 or later and needs nothing installed.

## Gates: it does not run on the pilot until all of these hold

1. The cancel-after timer (fbx-exchange #260) is merged **and deployed** on the pilot.
2. The page shows the operator-liquidity line on the pilot (fbx-exchange disclosure PR), and
   the outside price beside ours (plan 1zl E2).
3. The owner has seen this README and the end-to-end result, and says go.

## The key

- A **trade** key of one certification account that the operator uses for nothing else, with
  the `cancel_after` option. Make it on the page (Account, API keys, scope trade, cancel-after
  on). The page shows the secret once.
- It is **test money**. With it, the bot can place and cancel orders on that account, read its
  balance, orders and history, claim the daily faucet, and arm or disarm the account's timer.
  It cannot withdraw (no `withdraw` scope) and cannot touch any other account. Production
  makes no such key: the bot also refuses any `environment` but `certification` or `local`.
- It lives in one file, `~/.config/fbx-maker/key.json`, the line the page or
  `fbx-exchange key create` gives, mode 600, owned by the service user. The bot refuses a key
  file its group or others can read, or that another user owns. It never logs the secret.
- If the key may have leaked: revoke it on the page. Revoking cancels nothing, so stop the bot
  first (below) or let its timer lapse.

## Install (once, as root, then as the service user)

```sh
sudo useradd --create-home --shell /usr/sbin/nologin fbxmaker
sudo loginctl enable-linger fbxmaker
sudo -iu fbxmaker mkdir -p -m 700 /home/fbxmaker/fbx-ccxt /home/fbxmaker/.config/fbx-maker /home/fbxmaker/.local/state/fbx-maker /home/fbxmaker/.config/systemd/user
git -C <your fbx-ccxt checkout> archive <reviewed commit> | sudo -u fbxmaker tar -x -C /home/fbxmaker/fbx-ccxt
```

The server holds no GitHub credential: the code arrives as an archive of the reviewed commit.

As `fbxmaker`: put the key line in `~/.config/fbx-maker/key.json` (`chmod 600`), copy
`deploy/maker.example.toml` to `~/.config/fbx-maker/maker.toml`, and copy
`deploy/fbx-maker.service` to `~/.config/systemd/user/`. The service user is not the CI
runner's account.

## Settings (safe defaults; `maker.example.toml`)

| Setting | Default | Why |
| --- | --- | --- |
| `levels`, `lots` | 1, 50 | one quote a side of 0.005 BTC (plan 1zl 6.3) |
| `half_spread_bp` | 50 | bid at most 0.5% under the outside mid, ask at least 0.5% over |
| `requote_bp`, `min_requote_ms` | 10, 2,000 | re-quote on a 0.1% move, at most every 2 s |
| `divergence_stop_bp`, `_resume_bp` | 100, 50 | pull when our reference is 1% from the outside mid; back within 0.5% |
| `outside_max_age_ms` | 5,000 | pull on an outside price older than 5 s |
| `inventory_limit_lots` | 400 | ±0.04 BTC from the day's start; the side that would breach is not quoted |
| `max_open_orders`, `max_notional_usdt` | 4, 1,000 | hard caps, cancelling orders included |
| `loss_limit_usdt` | 300 | the day's loss marked to the outside mid; over it the bot stops for good (exit 4) |
| `timer_ms`, `rearm_every_ms`, `rearm_margin_ms` | 30,000, 10,000, 10,000 | the exchange cancels everything 30 s after the last committed re-arm |
| `rate_per_second`, `rate_burst` | 4, 4 | the account allows 20 a second |

The bot refuses to start on a setting outside its checks (exit 2).

## Start, stop, restart

```sh
systemctl --user daemon-reload && systemctl --user enable --now fbx-maker
systemctl --user stop fbx-maker
touch ~/.local/state/fbx-maker/STOP
```

- `stop` sends SIGTERM: the bot cancels all, waits until none is open and exits 0.
- The `STOP` file does the same within a second and keeps it from quoting on any later start
  until you delete the file.
- If the home server or its line dies, the exchange's timer cancels every order within 30 s of
  the last re-arm and holds the account's new orders until the bot arms again.
- **Restarts**: exit 3 (an error it did not understand; it cancelled all first) restarts after
  60 s, which is after the timer's 30 s. Three starts in 30 minutes and the unit stays down
  (`StartLimitBurst=3`). Exits 0, 2 and 4 never restart. After a stay-down, read the log, then
  `systemctl --user reset-failed fbx-maker` and start it by hand.

## Each day

```sh
systemctl --user status fbx-maker
journalctl --user -u fbx-maker --since today -o cat | grep -E '"event": "(stopping|stopped|pull|paused|rate_limited|unavailable|place_refused|off_market|stray)"'
journalctl --user -u fbx-maker --since today -o cat | grep -c '"event": "fill_seen"'
chronyc tracking
cat ~/.local/state/fbx-maker/day.json
```

- The service is `active (running)`, or stopped for a reason you know.
- No `stopping` with exit 3 or 4 you have not looked at; `pull` and `paused` lines name their
  reason (`outside_stale`, `divergence`, `no_reference`).
- The clock is synchronised (signing allows 5 s).
- `day.json` has today's starting equity and BTC; the page shows the account's balance.
- Once a UTC day, if the balance is low, claim the faucet on the page.
