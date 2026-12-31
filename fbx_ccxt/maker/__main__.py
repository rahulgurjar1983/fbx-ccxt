import argparse
import dataclasses
import os
import signal
import sys
import tempfile

from ..client import Client, RateBudget, SystemClock, UrllibTransport
from ..keyfile import KeyFileError, read_key
from .bot import EXIT_CONFIG, JsonLog, Maker
from .config import ConfigError, load, sweep_settings
from .status import status
from .outside import CoinbaseBook, CrossChecked, KrakenTicker
from .paper import PaperExchange
from .sweep import sweep
from .systemd import notifier

SWEEP_MS = 60_000
PAPER_LOOP_MS = 2_500
SWEEP_TIMEOUT_S = 5
SWEEP_RATE = 5


def host_problem(env, pid, ready):
    usec = env.get("WATCHDOG_USEC", "")
    if not env.get("NOTIFY_SOCKET") or not usec.isdigit() or int(usec) == 0 or env.get("WATCHDOG_PID", str(pid)) != str(pid):
        return "dead_man = host runs only under the systemd unit, with its watchdog and its sweep"
    return None if ready else "the service manager did not take this bot's ready message"


def read_trade_key(path):
    key = read_key(path)
    if key.scope != "trade":
        raise KeyFileError("the key is not a trade key")
    return key


def run_sweep(path, clock, log):
    try:
        base_url, key_file = sweep_settings(path)
        key = read_trade_key(key_file)
    except (ConfigError, KeyFileError, OSError) as e:
        log("not_swept", why=str(e))
        return EXIT_CONFIG
    return sweep(Client(base_url, key, UrllibTransport(SWEEP_TIMEOUT_S), clock, RateBudget(SWEEP_RATE, SWEEP_RATE, clock)), clock, log, SWEEP_MS)


def run_status(path, clock):
    try:
        cfg = load(path)
    except ConfigError as e:
        print(f"refused: {e}")
        return EXIT_CONFIG
    text, code = status(cfg.state_file, clock.now_ms())
    print(text)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m fbx_ccxt.maker", description="The FBX operator market maker (plan 2)")
    parser.add_argument("--config", required=True, help="the TOML settings file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="quote on paper from live public prices; no key is read and no order is sent")
    mode.add_argument("--sweep", action="store_true", help="cancel every open order of the account, confirm none is left, and exit")
    mode.add_argument("--status", action="store_true", help="print quoting normally, defensive since or stopped since from the state file; exit 0, 10, 11, or 12 for no state today")
    parser.add_argument("--seconds", type=int, default=0, help="stop a dry run after this long")
    args = parser.parse_args(argv)
    clock = SystemClock()
    log = JsonLog(sys.stdout, clock)
    if args.sweep:
        return run_sweep(args.config, clock, log)
    if args.status:
        return run_status(args.config, clock)
    try:
        cfg = load(args.config)
        key = None if args.dry_run else read_trade_key(cfg.key_file)
    except (ConfigError, KeyFileError, OSError) as e:
        log("refused", why=str(e))
        return EXIT_CONFIG
    signalled = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda n, _frame: signalled.append(n))
    timeout_s = cfg.request_timeout_ms / 1000
    budget = RateBudget(cfg.rate_per_second, cfg.rate_burst, clock)
    client = Client(cfg.base_url, key, UrllibTransport(timeout_s), clock, budget)
    outside = CoinbaseBook(cfg.outside_url, UrllibTransport(timeout_s, cfg.outside_ca or None), cfg.outside_max_age_ms)
    if cfg.cross_url:
        kraken = KrakenTicker(cfg.cross_url, UrllibTransport(timeout_s))
        outside = CrossChecked(outside, kraken, cfg.cross_apart_bp, cfg.cross_every_ms, cfg.cross_max_age_ms)
    if args.dry_run:
        return dry_run(cfg, PaperExchange(client, budget), outside, clock, log, signalled, args.seconds)
    notify = notifier(os.environ)
    problem = host_problem(os.environ, os.getpid(), notify("READY=1")) if cfg.dead_man == "host" else None
    if problem is not None:
        log("refused", why=problem)
        return EXIT_CONFIG
    if cfg.dead_man != "host":
        notify("READY=1")
    return Maker(cfg, client, outside, clock, log, lambda: bool(signalled), lambda: notify("WATCHDOG=1")).run()


def dry_run(cfg, paper, outside, clock, log, signalled, seconds):
    end = clock.now_ms() + seconds * 1000 if seconds else None
    with tempfile.TemporaryDirectory() as directory:
        cfg = dataclasses.replace(cfg, dead_man="paper", loop_ms=max(cfg.loop_ms, PAPER_LOOP_MS), state_file=os.path.join(directory, "day.json"))
        return Maker(cfg, paper, outside, clock, log, lambda: bool(signalled) or (end is not None and clock.now_ms() >= end)).run()


if __name__ == "__main__":
    sys.exit(main())
