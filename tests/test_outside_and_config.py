import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from fbx_ccxt.maker.config import Config, ConfigError, load
from fbx_ccxt.maker.outside import parse_book

NOW_MS = 1_800_000_000_000


def book(bid="80617.64", ask="80665.16", at_ms=NOW_MS, auction=False):
    when = datetime.fromtimestamp(at_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return json.dumps({"bids": [[bid, "1", 1]] if bid else [], "asks": [[ask, "1", 1]] if ask else [], "auction_mode": auction, "time": when}).encode()


class CoinbaseBook(unittest.TestCase):
    def test_a_fresh_book_gives_the_mid_rounded_down_to_the_tick(self):
        outside, reason = parse_book(book(), NOW_MS + 300, 5000)
        self.assertEqual((outside.mid, outside.at_ms, reason), (8_064_140, NOW_MS, "ok"))
        outside, _ = parse_book(book("100.00", "100.03"), NOW_MS, 5000)
        self.assertEqual(outside.mid, 10_001)

    def test_rule_3_refusals_give_no_mid(self):
        cases = {
            "stale": (book(at_ms=NOW_MS - 5001), NOW_MS),
            "ahead": (book(at_ms=NOW_MS + 1001), NOW_MS),
            "crossed": (book("80700.00", "80600.00"), NOW_MS),
            "auction": (book(auction=True), NOW_MS),
            "one_side": (book(ask=None), NOW_MS),
            "zero": (book("0", "0.01"), NOW_MS),
            "not_json": (b"<html>", NOW_MS),
        }
        for name, (raw, now) in cases.items():
            outside, reason = parse_book(raw, now, 5000)
            self.assertIsNone(outside, name)
            self.assertNotEqual(reason, "ok", name)


def config_file(directory, **changes):
    values = {"base_url": "https://pilot.example.test", "environment": "certification", "key_file": "/k", "state_file": "/s", "stop_file": "/stop", **changes}
    lines = [f"{k} = {json.dumps(v)}" for k, v in values.items()]
    path = os.path.join(directory, "maker.toml")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


class Settings(unittest.TestCase):
    def test_the_defaults_are_the_plans(self):
        with tempfile.TemporaryDirectory() as d:
            c = load(config_file(d))
        self.assertEqual((c.levels, c.lots, c.half_spread_bp, c.requote_bp), (1, 50, 50, 10))
        self.assertEqual((c.max_open_orders, c.max_notional_usdt, c.inventory_limit_lots, c.loss_limit_usdt), (4, 1000, 400, 300))
        self.assertEqual((c.timer_ms, c.rearm_every_ms, c.rearm_margin_ms), (30_000, 10_000, 10_000))
        self.assertEqual((c.rate_per_second, c.rate_burst), (4, 4))
        self.assertEqual((c.divergence_stop_bp, c.divergence_resume_bp, c.outside_max_age_ms), (100, 50, 5000))

    def test_unsafe_settings_are_refused(self):
        bad = [
            {"environment": "production"},
            {"base_url": "http://pilot.example.test"},
            {"half_spread_bp": 10, "requote_bp": 10},
            {"levels": 2, "lots": 30},
            {"levels": 4, "lots": 10},
            {"timer_ms": 20_000},
            {"rearm_margin_ms": 2_000},
            {"rate_per_second": 11},
            {"rate_burst": 6},
            {"max_open_orders": 1},
            {"divergence_resume_bp": 100},
            {"unknown_setting": 1},
            {"lots": "50"},
        ]
        for change in bad:
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaises(ConfigError, msg=change):
                    load(config_file(d, **change))

    def test_a_local_exchange_may_be_plain_http(self):
        with tempfile.TemporaryDirectory() as d:
            c = load(config_file(d, base_url="http://127.0.0.1:8080", environment="local"))
        self.assertIsInstance(c, Config)


if __name__ == "__main__":
    unittest.main()
