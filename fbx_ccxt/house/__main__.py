import argparse
import dataclasses
import os
import signal
import sys
import tempfile

from ..client import Client, RateBudget, SystemClock, UrllibTransport
from ..keyfile import KeyFileError
from ..maker.__main__ import read_trade_key, run_sweep
from ..maker.bot import EXIT_CONFIG, JsonLog
from ..maker.status import live_status
from ..maker.systemd import notifier
from . import momentum, reverter
from .base import ConfigError, DryClient

AGENTS = {"momentum": (momentum.load, momentum.Momentum), "reverter": (reverter.load, reverter.Reverter)}


def main(argv=None, clock=None):
    parser = argparse.ArgumentParser(prog="python -m fbx_ccxt.house", description="The FBX operator's house agents (plan 3)")
    parser.add_argument("agent", choices=sorted(AGENTS))
    parser.add_argument("--config", required=True, help="the TOML settings file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read public prices only and print the orders it would send; no key is read")
    mode.add_argument("--sweep", action="store_true", help="cancel every open order of the account, confirm none is left, and exit")
    mode.add_argument("--status", action="store_true", help="print live trading status; exit 0, 11, 12 for no state today, or 13 if stopped or stale")
    parser.add_argument("--seconds", type=int, default=0, help="stop a dry run after this long")
    args = parser.parse_args(argv)
    clock = clock or SystemClock()
    log = JsonLog(sys.stdout, clock)
    if args.sweep:
        return run_sweep(args.config, clock, log)
    load, agent = AGENTS[args.agent]
    try:
        cfg = load(args.config)
        key = None if args.dry_run or args.status else read_trade_key(cfg.key_file)
    except (ConfigError, KeyFileError, OSError) as e:
        if args.status:
            print(f"refused: {e}")
        else:
            log("refused", why=str(e))
        return EXIT_CONFIG
    if args.status:
        text, code = live_status(cfg.state_file, clock.now_ms(), house=True)
        print(text)
        return code
    signalled = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda n, _frame: signalled.append(n))
    client = Client(cfg.base_url, key, UrllibTransport(cfg.request_timeout_ms / 1000), clock, RateBudget(cfg.rate_per_second, cfg.rate_burst, clock))
    notify = notifier(os.environ)
    if args.dry_run:
        end = clock.now_ms() + args.seconds * 1000 if args.seconds else None
        with tempfile.TemporaryDirectory() as directory:
            cfg = dataclasses.replace(cfg, state_file=os.path.join(directory, "day.json"))
            return agent(cfg, DryClient(client), clock, log, lambda: bool(signalled) or (end is not None and clock.now_ms() >= end)).run()
    return agent(cfg, client, clock, log, lambda: bool(signalled), lambda: notify("WATCHDOG=1"), lambda: notify("READY=1")).run()


if __name__ == "__main__":
    sys.exit(main())
