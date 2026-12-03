import argparse
import signal
import sys

from ..client import Client, RateBudget, SystemClock, UrllibTransport
from ..keyfile import KeyFileError, read_key
from .bot import EXIT_CONFIG, JsonLog, Maker
from .config import ConfigError, load
from .outside import CoinbaseBook


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m fbx_ccxt.maker", description="The FBX operator market maker (plan 2, v0)")
    parser.add_argument("--config", required=True, help="the TOML settings file")
    args = parser.parse_args(argv)
    clock = SystemClock()
    log = JsonLog(sys.stdout, clock)
    try:
        cfg = load(args.config)
        key = read_key(cfg.key_file)
    except (ConfigError, KeyFileError, OSError) as e:
        log("refused", why=str(e))
        return EXIT_CONFIG
    if key.scope != "trade":
        log("refused", why="the key is not a trade key")
        return EXIT_CONFIG
    signalled = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda n, _frame: signalled.append(n))
    timeout_s = cfg.request_timeout_ms / 1000
    client = Client(cfg.base_url, key, UrllibTransport(timeout_s), clock, RateBudget(cfg.rate_per_second, cfg.rate_burst, clock))
    outside = CoinbaseBook(cfg.outside_url, UrllibTransport(timeout_s, cfg.outside_ca or None), cfg.outside_max_age_ms)
    maker = Maker(cfg, client, outside, clock, log, lambda: bool(signalled))
    return maker.run()


if __name__ == "__main__":
    sys.exit(main())
