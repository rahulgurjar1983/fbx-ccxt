import dataclasses
import io
import json
import os
import socket
import tempfile
import unittest

from fakes import MID, SATS_PER_LOT, SECRET_HEX, FakeClock, FakeExchange
from test_maker_bot import Rig

from fbx_ccxt.client import RateBudget
from fbx_ccxt.keyfile import KeyFileError, read_key, write_key
from fbx_ccxt.maker.bot import EXIT_CONFIG, EXIT_FAULT, EXIT_LIMIT, EXIT_STOPPED, JsonLog, Maker
from fbx_ccxt.maker.config import Config, ConfigError, load, validate
from fbx_ccxt.maker.outside import CrossChecked, KrakenTicker, Outside
from fbx_ccxt.maker.paper import PaperExchange
from fbx_ccxt.maker.quotes import ask_at, bid_at
from fbx_ccxt.maker.sweep import sweep
from fbx_ccxt.maker.systemd import notifier

EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "deploy", "maker.example.toml")
ACCEPTED = "accepted for this test"


def moved(bp):
    return MID + MID * bp // 10_000


def example(**changes):
    cfg = dataclasses.asdict(load(EXAMPLE))
    for name in ("base_url", "environment", "key_file", "state_file", "stop_file"):
        del cfg[name]
    return {**cfg, "dead_man": "host", "dead_man_exception": ACCEPTED, **changes}


def rig_for(test, **changes):
    rig = Rig(test, **example(**changes))
    rig.fx.force("POST", "/v1/orders/cancel-after", 405, {}, times=10**6)
    return rig


def events(rig, name):
    return [e for e in rig.logs() if e["event"] == name]


def prices(rig, side):
    return sorted(o.price for o in rig.fx.orders.values() if o.side == side)


class Ladder(unittest.TestCase):
    def test_three_orders_a_side_rest_at_the_example_distances_and_sizes(self):
        rig = rig_for(self)
        seen = {}
        rig.at(8, lambda: seen.update({o.price: o.lots for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(9), EXIT_STOPPED)
        want = {bid_at(MID, b): n for b, n in ((12, 20), (25, 50), (50, 100))}
        want.update({ask_at(MID, b): n for b, n in ((12, 20), (25, 50), (50, 100))})
        self.assertEqual(seen, want)

    def test_a_small_move_replaces_only_the_order_it_threatens(self):
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(10)))
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        later = rig.places()[6:]
        self.assertEqual([(r["body"]["side"], r["body"]["price"], r["body"]["lots"]) for r in later], [("sell", ask_at(moved(10), 12), 20)])
        self.assertEqual([e["why"] for e in events(rig, "cancelled")], ["near"])

    def test_a_quote_the_market_left_behind_is_brought_back(self):
        rig = rig_for(self)
        for i in range(1, 6):
            rig.at(8 + 4 * i, lambda i=i: setattr(rig.outside, "mid", moved(6 * i)))
        seen = {}
        rig.at(38, lambda: seen.update(bids=prices(rig, "buy")))
        self.assertEqual(rig.run(40), EXIT_STOPPED)
        self.assertIn("far", {e["why"] for e in events(rig, "cancelled")})
        self.assertGreaterEqual(seen["bids"][-1], bid_at(moved(30), 36))

    def test_a_quote_never_rests_past_the_outside_mid_on_a_fast_walk(self):
        rig = rig_for(self, jump_bp=1000)
        crossed = []
        for i in range(200):
            step = abs((i % 80) - 40)
            rig.at(6 + i, lambda s=step: (setattr(rig.outside, "mid", moved(2 * s)), setattr(rig.fx, "reference", moved(2 * s))))
            rig.at(6.99 + i, lambda: crossed.extend(o.id for o in rig.fx.orders.values() if (o.side == "buy") == (o.price >= rig.outside.mid)))
        self.assertEqual(rig.run(210), EXIT_STOPPED)
        self.assertEqual(crossed, [])
        self.assertEqual(rig.fx.self_trade_refusals, 0)
        self.assertEqual(rig.fx.natural_429, 0)

    def test_a_fill_under_half_the_size_costs_no_new_order(self):
        rig = rig_for(self)
        inner = lambda: min((o for o in rig.fx.orders.values() if o.side == "sell"), key=lambda o: o.price)
        rig.at(8, lambda: rig.fx.fill(inner().id, 9))
        seen = {}
        rig.at(14, lambda: seen.setdefault("places", len(rig.places())))
        rig.at(14, lambda: rig.fx.fill(inner().id, 2))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(seen["places"], 6)
        self.assertEqual([(r["body"]["side"], r["body"]["lots"]) for r in rig.places()[6:]], [("sell", 20)])


class PlaceBudget(unittest.TestCase):
    def test_a_day_of_wild_prices_stays_under_the_exchanges_order_limit(self):
        rig = rig_for(self, jump_bp=1000, place_budget_day=1600, place_budget_burst=200)
        for i in range(900):
            rig.at(6 + i, lambda i=i: setattr(rig.outside, "mid", moved(20 if i % 6 < 3 else -20)))
        self.assertEqual(rig.run(900), EXIT_STOPPED)
        self.assertLessEqual(len(rig.places()), 200 + 1600 * 900 // 86_400 + 1)
        self.assertGreater(len(rig.places()), 150)

    def test_with_the_budget_spent_a_threatened_quote_is_still_cancelled(self):
        rig = rig_for(self, place_budget_day=24, place_budget_burst=6)
        seen = {}
        rig.at(10, lambda: setattr(rig.outside, "mid", moved(10)))
        rig.at(16, lambda: seen.update(asks=prices(rig, "sell")))
        self.assertEqual(rig.run(18), EXIT_STOPPED)
        self.assertNotIn(ask_at(MID, 12), seen["asks"])
        self.assertTrue(events(rig, "budget_wait"))

    def test_the_budget_survives_a_restart(self):
        rig = rig_for(self)
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        with open(rig.cfg.state_file, encoding="utf-8") as f:
            state = json.load(f)
        self.assertLess(state["tokens_milli"], 195_000)
        again = Maker(rig.cfg, rig.client, rig.outside, rig.clock, JsonLog(io.StringIO(), rig.clock), lambda: True)
        again.load_budget()
        self.assertLess(again.tokens_milli, 196_000)

    def test_the_exchanges_own_order_limit_pauses_new_orders_for_half_an_hour(self):
        rig = rig_for(self)
        rig.fx.force("POST", "/v1/orders", 409, {"code": "too_many_orders", "message": "m"}, times=1)
        self.assertEqual(rig.run(1000), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), 1)
        self.assertTrue(events(rig, "place_hold"))


class DeadMan(unittest.TestCase):
    def test_without_the_exchanges_timer_the_default_gate_refuses_to_quote(self):
        rig = rig_for(self, dead_man="exchange", dead_man_exception="", max_unavailable_ms=20_000)
        self.assertEqual(rig.run(60), EXIT_CONFIG)
        self.assertEqual(rig.places(), [])
        self.assertIn("no cancel-after timer", rig.out.getvalue())

    def test_the_example_file_keeps_the_owners_gate(self):
        self.assertEqual(load(EXAMPLE).dead_man, "exchange")

    def test_the_host_gate_needs_a_written_exception(self):
        for exception in ("", "   "):
            with self.assertRaises(ConfigError):
                validate(Config(base_url="https://x.test", environment="certification", key_file="k", state_file="s", stop_file="t",
                                **example(dead_man_exception=exception)))

    def test_each_loop_feeds_the_watchdog(self):
        rig = rig_for(self)
        beats = []
        rig.maker.beat = lambda: beats.append(rig.clock.now_ms())
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertLess(max(b - a for a, b in zip(beats, beats[1:])), 15_000)
        self.assertGreater(len(beats), 5)

    def test_a_long_retry_after_does_not_starve_the_watchdog(self):
        rig = rig_for(self)
        beats = []
        rig.maker.beat = lambda: beats.append(rig.clock.now_ms())
        rig.at(8, lambda: rig.fx.force("GET", "/v1/orders/open", 429, {"code": "rate"}, {"Retry-After": "3600"}))
        self.assertEqual(rig.run(200), EXIT_STOPPED)
        self.assertLess(max(b - a for a, b in zip(beats, beats[1:])), 90_000)

    def test_a_missing_service_manager_socket_does_not_break_the_shutdown(self):
        rig = rig_for(self)
        rig.maker.beat = lambda: notifier({"NOTIFY_SOCKET": "/nonexistent/notify"})("WATCHDOG=1")
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertEqual(rig.fx.orders, {})

    def test_the_watchdog_message_reaches_the_service_managers_socket(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "notify")
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                s.bind(path)
                s.settimeout(2)
                notifier({"NOTIFY_SOCKET": path})("WATCHDOG=1")
                self.assertEqual(s.recv(64), b"WATCHDOG=1")

    def test_a_sweep_cancels_what_a_dead_bot_left(self):
        rig = rig_for(self)
        rig.fx.add_order("buy", 7_000_000, 5)
        rig.fx.force("DELETE", "/v1/orders", 502, {}, times=3)
        self.assertEqual(sweep(rig.client, rig.clock, JsonLog(rig.out, rig.clock), 60_000), EXIT_STOPPED)
        self.assertEqual(rig.fx.orders, {})

    def test_a_sweep_that_cannot_confirm_an_empty_book_fails(self):
        rig = rig_for(self)
        rig.fx.add_order("buy", 7_000_000, 5)
        rig.fx.force("DELETE", "/v1/orders", 502, {}, times=10**6)
        self.assertEqual(sweep(rig.client, rig.clock, JsonLog(rig.out, rig.clock), 60_000), EXIT_FAULT)


class Stops(unittest.TestCase):
    def test_a_fast_move_pulls_and_waits_out_its_pause(self):
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(90)))
        rig.at(12, lambda: setattr(rig.outside, "mid", moved(110)))
        seen = {}
        rig.at(20, lambda: seen.setdefault("paused", dict(rig.fx.orders)))
        rig.at(125, lambda: seen.setdefault("still", dict(rig.fx.orders)))
        rig.at(8, lambda: setattr(rig.fx, "reference", moved(90)))
        rig.at(150, lambda: seen.setdefault("back", dict(rig.fx.orders)))
        self.assertEqual(rig.run(152), EXIT_STOPPED)
        self.assertEqual((seen["paused"], seen["still"]), ({}, {}))
        self.assertEqual(len(seen["back"]), 6)
        self.assertIn("fast_move", rig.out.getvalue())

    def test_a_pause_over_a_sealed_batch_sends_one_cancel_all(self):
        rig = rig_for(self)
        rig.at(8, rig.fx.seal_all)
        rig.at(8, rig.outside.freeze)
        seen = {}
        rig.at(60, lambda: seen.update(cancel_alls=len(rig.fx.paths("DELETE", "/v1/orders"))))
        rig.at(61, rig.fx.outcome)
        self.assertEqual(rig.run(70), EXIT_STOPPED)
        self.assertEqual(seen["cancel_alls"], 1)
        self.assertEqual(rig.fx.orders, {})

    def test_an_order_that_lands_during_a_pause_is_cancelled(self):
        rig = rig_for(self)
        rig.at(8, rig.outside.freeze)
        rig.at(20, lambda: rig.fx.add_order("sell", ask_at(MID, 12), 20))
        seen = {}
        rig.at(25, lambda: seen.update(rig.fx.orders))
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertEqual(seen, {})

    def test_an_order_filled_before_its_cancel_is_counted_as_a_fill(self):
        rig = rig_for(self, state_every_ms=1_000)
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(10)))
        rig.at(8, lambda: rig.fx.force("DELETE", "/v1/orders/", 409, {"code": "already_filled"}))
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        self.assertEqual((events(rig, "state")[-1]["fills"], events(rig, "state")[-1]["fill_lots"]), (1, 20))

    def test_a_deploys_bad_gateway_pages_are_waited_out_and_quotes_return(self):
        rig = rig_for(self)
        rig.at(8, lambda: rig.fx.force("GET", "/v1/markets", 502, {}, times=30))
        seen = {}
        rig.at(20, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        rig.at(118, lambda: seen.setdefault("after", len(rig.fx.orders)))
        self.assertEqual(rig.run(120), EXIT_STOPPED)
        self.assertEqual((seen["during"], seen["after"]), ({}, 6))

    def test_an_exchange_that_never_returns_stops_the_bot(self):
        rig = rig_for(self)
        rig.at(8, lambda: rig.fx.force("GET", "/v1/markets", 502, {}, times=10**6))
        self.assertEqual(rig.run(3600), EXIT_FAULT)
        self.assertLess(rig.clock.now_ms() - rig.fx.requests[0]["at"], 400_000)

    def test_a_pull_that_fails_is_tried_again_while_the_exchange_is_away(self):
        rig = rig_for(self)
        rig.at(8, lambda: rig.fx.force("GET", "/v1/markets", 502, {}, times=40))
        rig.at(8, lambda: rig.fx.force("DELETE", "/v1/orders", 502, {}, times=2))
        seen = {}
        rig.at(18, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertEqual(seen["during"], {})

    def test_the_loss_limit_counts_trading_and_not_the_price_of_held_coins(self):
        rig = rig_for(self, jump_bp=5000, divergence_stop_bp=5000)
        rig.fx.btc = 100_000_000
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(-200)))
        rig.at(8, lambda: setattr(rig.fx, "reference", moved(-200)))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 301_000_000))
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        self.assertEqual(rig.fx.orders, {})


class Inventory(unittest.TestCase):
    def test_bought_inventory_moves_the_bids_away_and_leaves_the_asks(self):
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.fx, "btc", rig.fx.btc + 200 * SATS_PER_LOT))
        seen = {}
        rig.at(18, lambda: seen.update(bids=prices(rig, "buy"), asks=prices(rig, "sell")))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(seen["asks"], [ask_at(MID, b) for b in (12, 25, 50)])
        self.assertEqual(seen["bids"], [bid_at(MID, b) for b in (50, 12 + 15, 25)])

    def test_at_the_inventory_limit_only_the_reducing_side_is_quoted(self):
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.fx, "btc", rig.fx.btc - 395 * SATS_PER_LOT))
        rig.at(8, lambda: setattr(rig.fx, "usdt", rig.fx.usdt + 395 * MID))
        seen = {}
        rig.at(18, lambda: seen.update(bids=len(prices(rig, "buy")), asks=len(prices(rig, "sell"))))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(seen, {"bids": 3, "asks": 0})


class Faucet(unittest.TestCase):
    def test_a_low_balance_claims_once_and_is_not_counted_as_profit_or_inventory(self):
        rig = rig_for(self)
        rig.fx.usdt, rig.fx.btc = 0, 0
        rig.at(20, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 301_000_000))
        seen = {}
        rig.at(16, lambda: seen.setdefault("open", len(rig.fx.orders)))
        self.assertEqual(rig.run(40), EXIT_LIMIT)
        self.assertEqual((rig.fx.faucet_claims, seen["open"]), (1, 6))

    def test_a_refused_claim_is_not_repeated_that_day(self):
        rig = rig_for(self)
        rig.fx.usdt, rig.fx.btc, rig.fx.faucet_used = 100_000_000, 0, True
        self.assertEqual(rig.run(120), EXIT_STOPPED)
        self.assertEqual(rig.fx.faucet_claims, 1)
        self.assertIn("faucet_used", rig.out.getvalue())

    def test_a_claim_with_a_lost_answer_is_settled_from_the_balance_and_not_sent_again(self):
        rig = rig_for(self)
        rig.fx.usdt, rig.fx.btc = 0, 0
        rig.fx.lose_next = ("POST", "/v1/faucet")
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        [settled] = events(rig, "faucet_settled")
        self.assertEqual((rig.fx.faucet_claims, settled["usdt_micros"], settled["btc_sats"]), (1, 10_000_000_000, 10_000_000))

    def test_a_full_balance_claims_nothing(self):
        rig = rig_for(self)
        self.assertEqual(rig.run(30), EXIT_STOPPED)
        self.assertEqual(rig.fx.faucet_claims, 0)


class Kraken:
    def __init__(self, clock, mid=MID):
        self.clock, self.mid, self.down = clock, mid, False
        self.calls = 0

    def send(self, method, url, body, headers):
        self.calls += 1
        if self.down:
            return 500, {}, b""
        text = f"{self.mid // 100}.{self.mid % 100:02d}000"
        return 200, {}, json.dumps({"error": [], "result": {"XBTUSDT": {"a": [text, "1", "1.000"], "b": [text, "1", "1.000"]}}}).encode()


class First:
    def __init__(self, clock):
        self.clock, self.mid = clock, MID

    def read(self, now_ms):
        return Outside(self.mid, now_ms), "ok"


class CrossCheck(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.first, self.kraken = First(self.clock), Kraken(self.clock)
        self.both = CrossChecked(self.first, KrakenTicker("https://k.test", self.kraken), 50, 5_000, 15_000)

    def read(self):
        return self.both.read(self.clock.now_ms())

    def test_two_agreeing_sources_give_the_first_ones_mid(self):
        outside, why = self.read()
        self.assertEqual((outside.mid, why), (MID, "ok"))

    def test_sources_over_half_a_percent_apart_give_no_price(self):
        self.kraken.mid = moved(51)
        self.assertEqual(self.read(), (None, "cross_apart"))

    def test_a_silent_second_source_gives_no_price_after_fifteen_seconds(self):
        self.read()
        self.kraken.down = True
        self.clock.advance_ms(14_000)
        self.assertEqual(self.read()[1], "ok")
        self.clock.advance_ms(2_000)
        self.assertEqual(self.read(), (None, "cross_missing"))

    def test_the_second_source_is_read_at_most_every_five_seconds(self):
        for _ in range(20):
            self.read()
            self.clock.advance_ms(1_000)
        self.assertLessEqual(self.kraken.calls, 4)


class Reporting(unittest.TestCase):
    def test_each_utc_day_ends_with_one_state_line(self):
        rig = rig_for(self, state_every_ms=3_600_000)
        rig.at(20, lambda: setattr(rig.clock, "us", rig.clock.us + 57_600_000_000))
        self.assertEqual(rig.run(57_650), EXIT_STOPPED)
        [line] = events(rig, "day_end")
        for name in ("day", "places", "fills", "loss_micro", "inventory_lots"):
            self.assertIn(name, line)
        self.assertEqual(line["places"], 6)
        self.assertNotIn(SECRET_HEX, rig.out.getvalue())


class DryRun(unittest.TestCase):
    def test_paper_quotes_come_from_public_reads_only(self):
        rig = rig_for(self)
        clock = rig.clock
        paper = PaperExchange(rig.client, RateBudget(5, 5, clock))
        rig.maker.client = paper
        rig.maker.cfg = dataclasses.replace(rig.cfg, dead_man="paper", loop_ms=2_500)
        self.assertEqual(rig.run(60), EXIT_STOPPED)
        self.assertEqual({(r["method"], r["path"]) for r in rig.fx.requests}, {("GET", "/v1/markets")})
        gaps = [b["at"] - a["at"] for a, b in zip(rig.fx.requests, rig.fx.requests[1:])]
        self.assertGreaterEqual(min(gaps[1:]), 2_000)
        self.assertEqual(len(events(rig, "placed")), 6)
        self.assertTrue(events(rig, "quotes"))


class KeyFile(unittest.TestCase):
    def test_the_pages_key_is_stored_private_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "key.json")
            write_key(path, "ab" * 16, SECRET_HEX)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            key = read_key(path)
            self.assertEqual((key.id, key.scope, key.secret.hex()), ("ab" * 16, "trade", SECRET_HEX))
            with self.assertRaises(FileExistsError):
                write_key(path, "cd" * 16, SECRET_HEX)
            for key_id, secret in (("ab", SECRET_HEX), ("ab" * 16, "00")):
                with self.assertRaises(KeyFileError) as refused:
                    write_key(os.path.join(d, "other.json"), key_id, secret)
                self.assertNotIn(SECRET_HEX, str(refused.exception))


class ExampleFile(unittest.TestCase):
    def test_a_profile_without_its_safety_settings_is_refused(self):
        for change in ({"jump_bp": 0}, {"cross_url": ""}, {"place_budget_day": 1_900}, {"near_bp": [12, 25, 50]}, {"sizes_lots": [100, 100, 100]},
                       {"far_bp": [12, 75, 150]}, {"offsets_bp": [12, 25]}):
            with self.assertRaises(ConfigError, msg=change):
                validate(Config(base_url="https://x.test", environment="certification", key_file="k", state_file="s", stop_file="t",
                                **{k: tuple(v) if isinstance(v, list) else v for k, v in example(**change).items()}))


if __name__ == "__main__":
    unittest.main()
