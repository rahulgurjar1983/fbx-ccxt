import argparse
import dataclasses
import os
import signal
import sys
import tempfile

from ..client import Client, RateBudget, SystemClock, UrllibTransport
from ..keyfile import KeyFileError, read_key
from .bot import EXIT_CONFIG, JsonLog, Maker
from .config import ConfigError, load
from .outside import CoinbaseBook, CrossChecked, KrakenTicker
from .paper import PaperExchange
from .sweep import sweep
from .systemd import notifier

SWEEP_MS = 60_000
PAPER_LOOP_MS = 2_500


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m fbx_ccxt.maker", description="The FBX operator market maker (plan 2)")
    parser.add_argument("--config", required=True, help="the TOML settings file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="quote on paper from live public prices; no key is read and no order is sent")
    mode.add_argument("--sweep", action="store_true", help="cancel every open order of the account, confirm none is left, and exit")
    parser.add_argument("--seconds", type=int, default=0, help="stop a dry run after this long")
    args = parser.parse_args(argv)
    clock = SystemClock()
    log = JsonLog(sys.stdout, clock)
    try:
        cfg = load(args.config)
        key = None if args.dry_run else read_key(cfg.key_file)
    except (ConfigError, KeyFileError, OSError) as e:
        log("refused", why=str(e))
        return EXIT_CONFIG
    if key is not None and key.scope != "trade":
        log("refused", why="the key is not a trade key")
        return EXIT_CONFIG
    if not args.dry_run and not args.sweep and cfg.dead_man == "host" and not os.environ.get("WATCHDOG_USEC"):
        log("refused", why="dead_man = host runs only under the systemd unit, with its watchdog and its sweep")
        return EXIT_CONFIG
    signalled = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda n, _frame: signalled.append(n))
    timeout_s = cfg.request_timeout_ms / 1000
    budget = RateBudget(cfg.rate_per_second, cfg.rate_burst, clock)
    client = Client(cfg.base_url, key, UrllibTransport(timeout_s), clock, budget)
    if args.sweep:
        return sweep(client, clock, log, SWEEP_MS)
    outside = CoinbaseBook(cfg.outside_url, UrllibTransport(timeout_s, cfg.outside_ca or None), cfg.outside_max_age_ms)
    if cfg.cross_url:
        kraken = KrakenTicker(cfg.cross_url, UrllibTransport(timeout_s))
        outside = CrossChecked(outside, kraken, cfg.cross_apart_bp, cfg.cross_every_ms, cfg.cross_max_age_ms)
    if args.dry_run:
        return dry_run(cfg, PaperExchange(client, budget), outside, clock, log, signalled, args.seconds)
    notify = notifier(os.environ)
    notify("READY=1")
    return Maker(cfg, client, outside, clock, log, lambda: bool(signalled), lambda: notify("WATCHDOG=1")).run()


def dry_run(cfg, paper, outside, clock, log, signalled, seconds):
    end = clock.now_ms() + seconds * 1000 if seconds else None
    with tempfile.TemporaryDirectory() as directory:
        cfg = dataclasses.replace(cfg, dead_man="paper", loop_ms=max(cfg.loop_ms, PAPER_LOOP_MS), state_file=os.path.join(directory, "day.json"))
        return Maker(cfg, paper, outside, clock, log, lambda: bool(signalled) or (end is not None and clock.now_ms() >= end)).run()


if __name__ == "__main__":
    sys.exit(main())
