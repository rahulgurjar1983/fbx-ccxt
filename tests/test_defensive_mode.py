import contextlib
import io
import json
import os
import re
import unittest
from unittest.mock import patch

from fakes import MID, SATS_PER_LOT
from test_operating_profile import EXAMPLE, events, moved, rig_for

from fbx_ccxt.maker.__main__ import main
from fbx_ccxt.maker.bot import EXIT_STOPPED, EXIT_LIMIT, JsonLog, Maker
from fbx_ccxt.maker.config import ConfigError, load, validate

DEPLOY = os.path.dirname(EXAMPLE)
DAY_MS = 86_400_000
SOFT = 301_000_000
HARD = 901_000_000


def lose(rig, micros, at=8):
    rig.at(at, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - micros))


def jump_a_day(rig, at):
    rig.at(at, lambda: setattr(rig.clock, "us", rig.clock.us + 57_600_000_000))


def restart(rig):
    rig.maker = Maker(rig.cfg, rig.client, rig.outside, rig.clock, JsonLog(rig.out, rig.clock), rig.stop_requested)


def bp_from_mid(price):
    return abs(price - MID) * 10_000 / MID


class DefensiveQuotes(unittest.TestCase):
    def test_the_soft_limit_leaves_one_lot_a_side_at_twice_the_gap(self):
        rig = rig_for(self)
        normal, defensive = {}, {}
        rig.at(6, lambda: normal.update({o.side: o for o in rig.fx.orders.values()}))
        lose(rig, SOFT)
        rig.at(20, lambda: defensive.update({o.side: o for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(set(defensive), {"buy", "sell"})
        self.assertTrue(all(o.lots == 1 for o in defensive.values()))
        self.assertTrue(any(o.lots > 1 for o in normal.values()))
        for o in defensive.values():
            self.assertGreaterEqual(bp_from_mid(o.price), 24)
            self.assertLessEqual(bp_from_mid(o.price), 26)
        self.assertLess(defensive["buy"].price, MID)
        self.assertGreater(defensive["sell"].price, MID)

    def test_entering_defensive_mode_is_one_visible_line_and_stays_until_the_day_ends(self):
        rig = rig_for(self)
        lose(rig, SOFT)
        rig.at(14, lambda: setattr(rig.fx, "usdt", rig.fx.usdt + 200_000_000))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        [line] = events(rig, "mode")
        self.assertEqual(line["mode"], "defensive")
        self.assertEqual((line["limit_usdt"], line["hard_limit_usdt"]), (300, 900))
        self.assertGreater(line["loss_micro"], 300_000_000)
        self.assertTrue(all(o.lots == 1 for o in rig.fx.orders.values()))
        self.assertEqual({e["mode"] for e in events(rig, "state")} - {"normal"}, {"defensive"})

    def test_inventory_at_the_bound_quotes_only_the_side_that_reduces_it(self):
        for name, lots, cost, kept in (("long", 10, 400_000_000, "sell"), ("short", -10, SOFT, "buy")):
            with self.subTest(name):
                rig = rig_for(self, inventory_limit_lots=5)
                rig.at(8, lambda lots=lots: setattr(rig.fx, "btc", rig.fx.btc + lots * SATS_PER_LOT))
                lose(rig, cost)
                seen = []
                rig.at(20, lambda: seen.append({o.side for o in rig.fx.orders.values()}))
                self.assertEqual(rig.run(24), EXIT_STOPPED)
                self.assertEqual(seen, [{"buy", "sell"}])
                self.assertIn("inventory_bound", {e["why"] for e in events(rig, "cancelled")})

    def test_inside_the_bound_the_side_that_adds_inventory_sits_farther_out(self):
        rig = rig_for(self, inventory_limit_lots=10)
        rig.at(8, lambda: setattr(rig.fx, "btc", rig.fx.btc + 5 * SATS_PER_LOT))
        lose(rig, 400_000_000)
        orders = {}
        rig.at(20, lambda: orders.update({o.side: o for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(set(orders), {"buy", "sell"})
        self.assertGreater(bp_from_mid(orders["buy"].price), bp_from_mid(orders["sell"].price) + 5)

    def test_a_stale_cheap_ask_fills_the_bid_only_up_to_the_inventory_bound(self):
        rig = rig_for(self, inventory_limit_lots=3)
        lose(rig, SOFT, at=4)

        def hit():
            for o in rig.fx.open_side("buy"):
                rig.fx.fill(o.id, o.lots)

        for i in range(8):
            rig.at(10 + 3 * i, hit)
        seen = {}
        rig.at(38, lambda: seen.update(held=rig.fx.btc + rig.fx.reserved_btc() - 10_000_000, buys=len(rig.fx.open_side("buy")), sells=len(rig.fx.open_side("sell"))))
        self.assertEqual(rig.run(40), EXIT_STOPPED)
        self.assertGreater(seen["held"], 3 * SATS_PER_LOT)
        self.assertLessEqual(seen["held"], 13 * SATS_PER_LOT)
        self.assertEqual((seen["buys"], seen["sells"]), (1, 1))


class HardStop(unittest.TestCase):
    def test_the_hard_limit_cancels_everything_and_exits_4(self):
        rig = rig_for(self)
        lose(rig, HARD)
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        self.assertEqual(rig.fx.orders, {})
        [stop] = events(rig, "stopping")
        self.assertEqual((stop["limit_usdt"], stop["hard_limit_usdt"]), (300, 900))
        with open(rig.cfg.state_file, encoding="utf-8") as f:
            self.assertGreater(json.load(f)["stopped_since_ms"], 0)

    def test_the_hard_limit_is_a_multiple_of_the_soft_one_and_never_below_it(self):
        rig = rig_for(self, hard_loss_multiple=2)
        lose(rig, 601_000_000)
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        for bad in (0, -1):
            with self.assertRaises(ConfigError):
                validate(load_example(hard_loss_multiple=bad))

    def test_a_restart_the_same_day_stays_stopped_and_the_next_day_quotes_again(self):
        rig = rig_for(self)
        lose(rig, HARD)
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        placed = len(rig.places())
        restart(rig)
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), placed)
        self.assertEqual(rig.fx.orders, {})
        self.assertEqual(events(rig, "mode")[-1]["mode"], "stopped")
        restart(rig)
        jump_a_day(rig, 10)
        seen = []
        rig.at(10.1, lambda: None)
        rig.at(57_660, lambda: seen.append({o.side for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(57_700), EXIT_STOPPED)
        self.assertGreater(len(rig.places()), placed)
        self.assertEqual(events(rig, "mode")[-1]["mode"], "normal")
        self.assertEqual(seen, [{"buy", "sell"}])

    def test_a_stopped_bot_honours_the_stop_file_and_beats_the_watchdog(self):
        rig = rig_for(self)
        lose(rig, HARD)
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        beats = []
        restart(rig)
        rig.maker.beat = lambda: beats.append(1)
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertGreater(len(beats), 10)


class Rollover(unittest.TestCase):
    def test_the_utc_day_restores_normal_quoting_by_itself(self):
        rig = rig_for(self)
        lose(rig, SOFT)
        jump_a_day(rig, 20)
        seen = []
        rig.at(57_660, lambda: seen.append(sorted((o.side, o.lots) for o in rig.fx.orders.values())))
        self.assertEqual(rig.run(57_700), EXIT_STOPPED)
        modes = [e["mode"] for e in events(rig, "mode")]
        self.assertEqual(modes, ["defensive", "normal"])
        self.assertEqual(events(rig, "mode")[-1]["reason"], "utc_day_rollover")
        [book] = seen
        self.assertEqual({side for side, _ in book}, {"buy", "sell"})
        self.assertTrue(any(lots > 1 for _, lots in book))

    def test_a_restart_inside_the_day_is_still_defensive(self):
        rig = rig_for(self)
        lose(rig, SOFT)
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        restart(rig)
        seen = []
        rig.at(12, lambda: seen.append({o.lots for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        self.assertEqual(seen, [{1}])
        self.assertEqual([e["mode"] for e in events(rig, "mode")], ["defensive", "defensive"])


class Status(unittest.TestCase):
    def config(self, rig):
        text = open(EXAMPLE, encoding="utf-8").read()
        for name, value in (("key_file", rig.cfg.key_file), ("state_file", rig.cfg.state_file), ("stop_file", rig.cfg.stop_file)):
            text = re.sub(rf"^{name} = .*$", f'{name} = "{value}"', text, flags=re.M)
        path = os.path.join(os.path.dirname(rig.cfg.state_file), "maker.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def read(self, rig):
        from fbx_ccxt.maker.status import status
        return status(rig.cfg.state_file, rig.clock.now_ms())

    def test_a_watcher_reads_normal_defensive_and_stopped_from_one_line(self):
        rig = rig_for(self)
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertEqual(self.read(rig), ("quoting normally", 0))
        lose(rig, SOFT, at=1)
        restart(rig)
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        text, code = self.read(rig)
        self.assertRegex(text, r"^defensive since 2027-01-15 \d\d:\d\d:\d\d UTC")
        self.assertEqual(code, 10)
        lose(rig, HARD, at=1)
        restart(rig)
        self.assertEqual(rig.run(10), EXIT_LIMIT)
        text, code = self.read(rig)
        self.assertRegex(text, r"^stopped since 2027-01-15 \d\d:\d\d:\d\d UTC")
        self.assertEqual(code, 11)
        self.assertEqual(self.read_for_day(rig, DAY_MS), ("no state for today", 12))

    def read_for_day(self, rig, plus_ms):
        from fbx_ccxt.maker.status import status
        return status(rig.cfg.state_file, rig.clock.now_ms() + plus_ms)

    def test_the_command_line_prints_the_status_and_exits_with_its_code(self):
        rig = rig_for(self)

        def read_status():
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch("fbx_ccxt.maker.__main__.SystemClock", return_value=rig.clock):
                code = main(["--config", self.config(rig), "--status"])
            return out.getvalue().strip(), code

        def read_yesterdays_state():
            with open(rig.cfg.state_file, encoding="utf-8") as f:
                state = json.load(f)
            state["day"] = "2000-01-01"
            with open(rig.cfg.state_file, "w", encoding="utf-8") as f:
                json.dump(state, f)
            self.assertEqual(read_status(), ("no state for today", 12))

        rig.at(5, read_yesterdays_state)
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertEqual(read_status(), ("stopped", 13))


def load_example(**changes):
    from test_operating_profile import example
    from fbx_ccxt.maker.config import Config
    cfg = example(**changes)
    return Config(base_url="http://127.0.0.1:8080", environment="local", key_file="k", state_file="s", stop_file="t", **cfg)


class UnitFile(unittest.TestCase):
    def test_exit_4_restarts_and_only_a_bad_config_never_does(self):
        with open(os.path.join(DEPLOY, "fbx-maker.service"), encoding="utf-8") as f:
            lines = dict(line.strip().split("=", 1) for line in f if "=" in line)
        self.assertEqual(lines["RestartPreventExitStatus"].split(), ["2"])
        self.assertEqual(lines["Restart"], "on-failure")

    def test_the_example_settings_state_the_defensive_numbers(self):
        c = load(EXAMPLE)
        self.assertEqual((c.hard_loss_multiple, c.defensive_lots, c.defensive_spread_multiple), (3, 1, 2))


class SecondPrice(unittest.TestCase):
    def fill_price(self, rule, quote, limit, competing):
        return limit if rule == "today" else max(quote, competing)

    def test_a_hit_on_the_ask_under_either_rule_is_booked_honestly_and_bounded_by_the_quote(self):
        losses = {}
        for rule in ("today", "second_price"):
            with self.subTest(rule):
                rig = rig_for(self, loss_limit_usdt=5, jump_bp=5000, divergence_stop_bp=5000, divergence_resume_bp=2500)
                rig.fx.btc = 100_000 * SATS_PER_LOT
                seen = {}

                def hit():
                    [ask] = rig.fx.open_side("sell")
                    quote, lots = ask.price, ask.lots
                    p = self.fill_price(rule, quote, quote + 20_000, quote + 5_000)
                    rig.fx.fill(ask.id, lots, price=p)
                    seen.update(quote=quote, price=p, lots=lots)
                    new = moved(2000)
                    rig.outside.mid = new
                    rig.fx.reference = new
                    seen["fair"] = new

                rig.at(8, hit)
                self.assertEqual(rig.run(16), EXIT_STOPPED)
                [line] = events(rig, "mode")
                self.assertEqual(line["mode"], "defensive")
                self.assertEqual(line["loss_micro"], seen["lots"] * (seen["fair"] - seen["price"]))
                self.assertLessEqual(line["loss_micro"], seen["lots"] * (seen["fair"] - seen["quote"]))
                losses[rule] = (seen["quote"], line["loss_micro"])
        self.assertEqual(losses["today"][0], losses["second_price"][0])
        self.assertGreaterEqual(losses["second_price"][1], losses["today"][1])
