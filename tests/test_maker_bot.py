import io
import json
import os
import tempfile
import unittest

from fakes import MID, SECRET_HEX, SATS_PER_LOT, FakeClock, FakeExchange, FakeOutside
from test_client import key_file

from fbx_ccxt.client import Client, RateBudget
from fbx_ccxt.keyfile import read_key
from fbx_ccxt.maker.bot import EXIT_FAULT, EXIT_LIMIT, EXIT_STOPPED, JsonLog, Maker
from fbx_ccxt.maker.config import Config, validate
from fbx_ccxt.maker.quotes import ask_at, bid_at


class Rig:
    def __init__(self, test, **changes):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        d = self.dir.name
        self.clock = FakeClock()
        self.fx = FakeExchange(self.clock)
        self.outside = FakeOutside(self.clock)
        settings = {"base_url": "http://127.0.0.1:8080", "environment": "local", "key_file": key_file(d),
                    "state_file": os.path.join(d, "state.json"), "stop_file": os.path.join(d, "STOP"), **changes}
        self.cfg = validate(Config(**settings))
        key = read_key(self.cfg.key_file)
        self.client = Client(self.cfg.base_url, key, self.fx, self.clock, RateBudget(self.cfg.rate_per_second, self.cfg.rate_burst, self.clock))
        self.out = io.StringIO()
        self.events = []
        self.end_ms = None
        self.clock.hooks.append(self.fire)
        self.maker = Maker(self.cfg, self.client, self.outside, self.clock, JsonLog(self.out, self.clock), self.stop_requested)

    def at(self, seconds, action):
        self.events.append([self.clock.now_ms() + int(seconds * 1000), action])

    def fire(self):
        due = [e for e in self.events if e[0] <= self.clock.now_ms()]
        for e in due:
            self.events.remove(e)
            e[1]()

    def stop_requested(self):
        return self.end_ms is not None and self.clock.now_ms() >= self.end_ms

    def run(self, seconds):
        self.end_ms = self.clock.now_ms() + int(seconds * 1000)
        return self.maker.run()

    def logs(self):
        return [json.loads(line) for line in self.out.getvalue().splitlines()]

    def places(self, side=None):
        return [r for r in self.fx.paths("POST", "/v1/orders") if side is None or r["body"]["side"] == side]

    def first(self, method, path):
        for i, r in enumerate(self.fx.requests):
            if r["method"] == method and r["path"] == path:
                return i
        return None


class Timer(unittest.TestCase):
    def test_the_timer_is_armed_before_the_first_order(self):
        rig = Rig(self)
        self.assertEqual(rig.run(5), EXIT_STOPPED)
        arm, place = rig.first("POST", "/v1/orders/cancel-after"), rig.first("POST", "/v1/orders")
        self.assertIsNotNone(place)
        self.assertLess(arm, place)
        self.assertEqual(rig.fx.requests[arm]["body"]["timeout_ms"], 30_000)

    def test_rearmed_every_ten_seconds_and_never_lapses(self):
        rig = Rig(self)
        self.assertEqual(rig.run(65), EXIT_STOPPED)
        arms = [r["at"] for r in rig.fx.paths("POST", "/v1/orders/cancel-after")]
        self.assertGreaterEqual(len(arms), 6)
        self.assertLessEqual(max(b - a for a, b in zip(arms, arms[1:])), 11_000)
        self.assertEqual(rig.fx.lapses, 0)
        self.assertEqual(rig.fx.disarms(), [])

    def test_an_unanswered_rearm_resends_its_op_then_stops_before_the_deadline(self):
        rig = Rig(self)
        rig.at(3, lambda: rig.fx.force("POST", "/v1/orders/cancel-after", 503, {"code": "unavailable", "message": "m", "outcome": "unknown"}, {"Retry-After": "1"}, times=1000))
        self.assertEqual(rig.run(120), EXIT_FAULT)
        arms = rig.fx.paths("POST", "/v1/orders/cancel-after")
        self.assertEqual(len({r["body"]["op"]["id"] for r in arms[1:]}), 1, "every resend carries the same op")
        stop = rig.fx.paths("DELETE", "/v1/orders")[-1]["at"]
        deadline = arms[0]["at"] + 30_000
        self.assertLessEqual(stop, deadline - 7_500)
        self.assertEqual(rig.fx.orders, {})
        self.assertEqual(rig.fx.disarms(), [])

    def test_a_lapsed_timer_stops_the_bot(self):
        rig = Rig(self)
        rig.at(5, rig.fx.lapse_now)
        rig.at(5.1, lambda: setattr(rig.outside, "mid", MID + 20_000))
        self.assertEqual(rig.run(30), EXIT_FAULT)
        self.assertIn("held", json.dumps(rig.logs()))


class Start(unittest.TestCase):
    def test_leftovers_are_cancelled_before_the_first_quote(self):
        rig = Rig(self)
        rig.fx.add_order("buy", 7_000_000, 5)
        rig.fx.add_order("sell", 9_000_000, 5)
        self.assertEqual(rig.run(5), EXIT_STOPPED)
        cancel, place = rig.first("DELETE", "/v1/orders"), rig.first("POST", "/v1/orders")
        self.assertIsNotNone(place)
        self.assertLess(cancel, place)
        self.assertEqual(rig.places()[0]["body"]["lots"], 50)


class Quoting(unittest.TestCase):
    def quoted(self, rig):
        return {o.side: (o.price, o.lots) for o in rig.fx.orders.values()}

    def test_one_quote_a_side_around_the_outside_mid(self):
        rig = Rig(self)
        rig.at(4, lambda: self.assertEqual(self.quoted(rig), {"buy": (bid_at(MID, 50), 50), "sell": (ask_at(MID, 50), 50)}))
        self.assertEqual(rig.run(5), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), 2)
        self.assertEqual(rig.fx.orders, {})

    def test_a_fill_is_requoted(self):
        rig = Rig(self)

        def hit():
            [ask] = rig.fx.open_side("sell")
            rig.fx.fill(ask.id, 50)

        rig.at(4, hit)
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertEqual(len(rig.places("sell")), 2)
        self.assertIn("fill_seen", [e["event"] for e in rig.logs()])

    def test_a_mid_move_past_the_threshold_requotes_and_a_small_one_does_not(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 5 // 10_000))
        rig.at(10, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        self.assertEqual(len(rig.places("buy")), 2)
        self.assertEqual(rig.places("buy")[-1]["body"]["price"], bid_at(MID + MID * 20 // 10_000, 50))

    def test_a_stray_order_is_cancelled(self):
        rig = Rig(self)
        stray = []
        rig.at(5, lambda: stray.append(rig.fx.add_order("buy", 7_000_000, 1)))
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertIn(f"/v1/orders/{stray[0]}", [r["path"] for r in rig.fx.paths("DELETE")])

    def test_a_queued_cancel_holds_the_replacement_until_the_order_is_gone(self):
        rig = Rig(self)
        rig.at(4, rig.fx.seal_all)
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        rig.at(12, rig.fx.outcome)
        self.assertEqual(rig.run(18), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_side_seen, 1)
        buys = rig.places("buy")
        self.assertEqual(len(buys), 2)
        self.assertGreaterEqual(buys[1]["at"], rig.clock.now_ms() - 6_000 - 1)

    def test_changes_start_at_most_every_two_seconds(self):
        rig = Rig(self)
        for i in range(30):
            rig.at(3 + i, lambda i=i: setattr(rig.outside, "mid", MID + (1 if i % 2 else -1) * MID * 15 // 10_000))
        self.assertEqual(rig.run(40), EXIT_STOPPED)
        buys = [r["at"] for r in rig.places("buy")]
        self.assertGreaterEqual(min(b - a for a, b in zip(buys, buys[1:])), 2_000)
        self.assertTrue(all(r["at"] % 500 >= 150 for r in rig.places()))


class Pulls(unittest.TestCase):
    def test_a_stale_outside_price_pulls_and_fresh_resumes(self):
        rig = Rig(self)
        rig.at(4, rig.outside.freeze)
        rig.at(20, rig.outside.thaw)
        seen = {}
        rig.at(12, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(26), EXIT_STOPPED)
        self.assertEqual(seen["during"], {})
        self.assertTrue(any(r["at"] > rig.clock.now_ms() - 6_500 for r in rig.places()))

    def test_no_reference_pulls(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "reference", None))
        seen = {}
        rig.at(8, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertEqual(seen["during"], {})

    def test_divergence_pulls_and_resumes_only_within_half_a_percent(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "reference", MID + MID * 110 // 10_000))
        rig.at(10, lambda: setattr(rig.fx, "reference", MID + MID * 70 // 10_000))
        rig.at(20, lambda: setattr(rig.fx, "reference", MID + MID * 40 // 10_000))
        seen = {}
        rig.at(9, lambda: seen.setdefault("diverged", dict(rig.fx.orders)))
        rig.at(19, lambda: seen.setdefault("between", dict(rig.fx.orders)))
        rig.at(27, lambda: seen.setdefault("resumed", dict(rig.fx.orders)))
        self.assertEqual(rig.run(28), EXIT_STOPPED)
        self.assertEqual((seen["diverged"], seen["between"]), ({}, {}))
        self.assertEqual(len(seen["resumed"]), 2)

    def test_a_quote_past_the_outside_mid_is_cancelled_at_once(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.outside, "mid", bid_at(MID, 50) - 1))
        rig.at(4, lambda: setattr(rig.fx, "reference", bid_at(MID, 50) - 1))
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        first_buy = rig.places("buy")[0]
        cancels = [r for r in rig.fx.paths("DELETE") if r["at"] >= 4_000 + rig.fx.requests[0]["at"]]
        self.assertTrue(cancels)
        self.assertLessEqual(cancels[0]["at"] - (rig.fx.requests[0]["at"] + 4_000), 1_500)
        self.assertIsNotNone(first_buy)


class Guards(unittest.TestCase):
    def test_a_queued_cancel_blocks_its_side_even_under_a_loose_notional_cap(self):
        rig = Rig(self, max_notional_usdt=5_000)
        rig.at(4, rig.fx.seal_all)
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        rig.at(12, rig.fx.outcome)
        self.assertEqual(rig.run(18), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_side_seen, 1)

    def test_a_new_bid_never_crosses_a_sealed_ask_after_a_jump(self):
        rig = Rig(self, max_notional_usdt=5_000)

        def seal_ask():
            for o in rig.fx.open_side("sell"):
                o.sealed = True

        jumped = MID + MID * 120 // 10_000
        rig.at(4, seal_ask)
        rig.at(4, lambda: setattr(rig.outside, "mid", jumped))
        rig.at(4, lambda: setattr(rig.fx, "reference", jumped))
        rig.at(9, rig.fx.outcome)
        self.assertEqual(rig.run(16), EXIT_STOPPED)
        self.assertEqual(rig.fx.self_trade_refusals, 0)
        self.assertIn("would cross an own order", rig.out.getvalue())
        self.assertEqual(rig.places("buy")[-1]["body"]["price"], bid_at(jumped, 50))

    def test_the_open_order_cap_counts_cancelling_orders(self):
        rig = Rig(self, levels=2, lots=25, max_open_orders=4, max_notional_usdt=5_000)

        def stray():
            oid = rig.fx.add_order("sell", 9_000_000, 1)
            rig.fx.orders[oid].sealed = True

        rig.at(4, stray)
        rig.at(6, lambda: rig.fx.fill(rig.fx.open_side("buy")[0].id, 25) if len(rig.fx.open_side("buy")) > 1 else None)
        rig.at(10, rig.fx.outcome)
        self.assertEqual(rig.run(14), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_open_after_place, 4)
        self.assertIn("open order cap", rig.out.getvalue())

    def test_the_notional_cap_holds(self):
        rig = Rig(self, max_notional_usdt=500)
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_notional_seen, 500 * 1_000_000)
        self.assertEqual(len(rig.places()), 1)

    def test_an_off_market_quote_is_cancelled_inside_the_requote_wait(self):
        rig = Rig(self, min_requote_ms=10_000)
        start = []
        rig.at(4, lambda: start.append(rig.clock.now_ms()))
        rig.at(4, lambda: setattr(rig.outside, "mid", bid_at(MID, 50) - 1))
        rig.at(4, lambda: setattr(rig.fx, "reference", bid_at(MID, 50) - 1))
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        bid = rig.places("buy")[0]
        cancel = [r for r in rig.fx.paths("DELETE") if r["at"] >= start[0]][0]
        self.assertLessEqual(cancel["at"] - start[0], 1_500)
        self.assertIn(cancel["path"], ("/v1/orders/100", "/v1/orders/101"))
        self.assertTrue(bid)

    def test_a_partial_fill_requotes_the_side_at_full_size(self):
        rig = Rig(self)
        ask = []
        rig.at(4, lambda: ask.append(rig.fx.open_side("sell")[0].id))
        rig.at(4, lambda: rig.fx.fill(ask[0], 20))
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        self.assertIn(f"/v1/orders/{ask[0]}", [r["path"] for r in rig.fx.paths("DELETE")])
        self.assertEqual(rig.places("sell")[-1]["body"]["lots"], 50)
        self.assertEqual(len(rig.places("sell")), 2)


class Answers(unittest.TestCase):
    def test_reads_failing_with_quotes_live_pull_them_at_once(self):
        rig = Rig(self)
        rig.at(4, lambda: rig.fx.force("GET", "/v1/orders/open", 503, {"code": "unavailable", "message": "m", "outcome": "unknown"}, {"Retry-After": "1"}, times=6))
        seen = {}
        rig.at(6.5, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(seen["during"], {})

    def lost_place(self, pull_fails):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        rig.at(4, lambda: setattr(rig.fx, "lose_next", ("POST", "/v1/orders")))
        if pull_fails:
            rig.at(4, lambda: rig.fx.force("DELETE", "/v1/orders", 503, {"code": "unavailable", "message": "m", "outcome": "unknown"}, {"Retry-After": "1"}))
        self.assertEqual(rig.run(14), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_side_seen, 1)
        return rig, rig.places()[2:]

    def test_a_lost_place_answer_is_pulled_before_any_new_place(self):
        rig, later = self.lost_place(pull_fails=False)
        lost_at = later[0]["at"]
        pulls = [r["at"] for r in rig.fx.paths("DELETE", "/v1/orders") if r["at"] >= lost_at]
        self.assertTrue(pulls)
        self.assertTrue(all(r["at"] >= pulls[0] for r in later[1:]))

    def test_a_lost_place_answer_whose_pull_fails_is_resent_with_its_client_id_first(self):
        _, later = self.lost_place(pull_fails=True)
        ids = [r["body"]["client_id"] for r in later]
        self.assertEqual(ids[0], ids[1], "the resend comes before any other place")
        self.assertEqual(len(ids), len(set(ids)) + 1, "exactly one client id is sent twice")

    def test_a_partly_placed_ladder_is_not_churned(self):
        rig = Rig(self, levels=2, lots=25, max_notional_usdt=700)
        self.assertEqual(rig.run(12), EXIT_STOPPED)
        self.assertLessEqual(len(rig.places()), 3)
        self.assertEqual([r for r in rig.fx.paths("DELETE") if r["path"] != "/v1/orders"], [])

    def test_shutdown_reads_open_orders_before_resending_cancel_all(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "lose_next", ("DELETE", "/v1/orders")))
        self.assertEqual(rig.run(4.5), EXIT_STOPPED)
        cancel_alls = rig.fx.paths("DELETE", "/v1/orders")
        self.assertEqual(len(cancel_alls), 1)
        self.assertEqual(rig.fx.orders, {})


class Errors(unittest.TestCase):
    def test_a_429_waits_its_retry_after(self):
        rig = Rig(self)
        rig.at(4, lambda: rig.fx.force("GET", "/v1/orders/open", 429, {"code": "rate", "message": "m"}, {"Retry-After": "3"}, times=2))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        refused = [i for i, r in enumerate(rig.fx.requests) if r["path"] == "/v1/orders/open" and r["at"] >= rig.fx.requests[0]["at"] + 4_000]
        for i in refused[:2]:
            nxt = next(r for r in rig.fx.requests[i + 1:] if "fbx-key" in r["headers"])
            self.assertGreaterEqual(nxt["at"] - rig.fx.requests[i]["at"], 3_000)
        self.assertEqual(rig.fx.natural_429, 0)

    def test_five_429s_in_a_row_stop(self):
        rig = Rig(self)
        rig.at(4, lambda: rig.fx.force("GET", "/v1/orders/open", 429, {"code": "rate", "message": "m"}, {"Retry-After": "1"}, times=1000))
        self.assertEqual(rig.run(300), EXIT_FAULT)
        self.assertEqual(rig.fx.orders, {})

    def test_an_unknown_refusal_cancels_all_exits_3_and_leaves_the_timer_armed(self):
        rig = Rig(self)
        rig.at(4, lambda: rig.fx.force("POST", "/v1/orders", 409, {"code": "surprise", "message": "m"}, times=1000))
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        self.assertEqual(rig.run(30), EXIT_FAULT)
        self.assertEqual(rig.fx.orders, {})
        self.assertTrue(rig.fx.paths("DELETE", "/v1/orders"))
        self.assertEqual(rig.fx.disarms(), [])
        self.assertEqual(rig.fx.timer["state"], "armed")

    def test_a_new_generation_stops(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "generation", "00" * 16))
        self.assertEqual(rig.run(20), EXIT_FAULT)


class Limits(unittest.TestCase):
    def test_caps_hold_and_no_self_trade_on_a_price_walk_with_fills(self):
        rig = Rig(self)
        for i in range(120):
            step = (i % 40) - 20
            rig.at(3 + i, lambda step=step: setattr(rig.outside, "mid", MID + MID * step * 15 // 10_000))
            rig.at(3 + i, lambda step=step: setattr(rig.fx, "reference", MID + MID * step * 15 // 10_000))
        for i in range(0, 120, 7):
            rig.at(3.5 + i, lambda: [rig.fx.fill(o.id, 10) for o in list(rig.fx.orders.values())[:1]])
        self.assertEqual(rig.run(125), EXIT_STOPPED)
        self.assertLessEqual(rig.fx.max_open_seen, 4)
        self.assertLessEqual(rig.fx.max_notional_seen, 1_000 * 1_000_000)
        self.assertEqual(rig.fx.self_trade_refusals, 0)
        self.assertEqual(rig.fx.natural_429, 0)

    def test_inventory_at_its_limit_stops_that_side(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "btc", rig.fx.btc + 400 * SATS_PER_LOT))
        rig.at(4, lambda: setattr(rig.outside, "mid", MID + MID * 20 // 10_000))
        self.assertEqual(rig.run(12), EXIT_STOPPED)
        later = [r for r in rig.places() if r["at"] > rig.fx.requests[0]["at"] + 4_000]
        self.assertTrue(later)
        self.assertEqual({r["body"]["side"] for r in later}, {"sell"})

    def test_a_loss_over_the_limit_exits_4(self):
        rig = Rig(self)
        rig.at(4, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 301 * 1_000_000))
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        self.assertEqual(rig.fx.orders, {})


class Stopping(unittest.TestCase):
    def test_the_stop_file_cancels_all_and_exits_0(self):
        rig = Rig(self)

        def touch():
            with open(rig.cfg.stop_file, "w", encoding="utf-8"):
                pass

        rig.at(5, touch)
        self.assertEqual(rig.run(60), EXIT_STOPPED)
        self.assertLess(rig.clock.now_ms() - rig.fx.requests[0]["at"], 12_000)
        self.assertEqual(rig.fx.orders, {})
        self.assertEqual(rig.fx.disarms(), [])

    def test_a_stop_file_at_start_places_nothing(self):
        rig = Rig(self)
        with open(rig.cfg.stop_file, "w", encoding="utf-8"):
            pass
        self.assertEqual(rig.run(5), EXIT_STOPPED)
        self.assertEqual(rig.places(), [])

    def test_logs_are_json_lines_without_the_secret(self):
        rig = Rig(self)
        rig.run(12)
        text = rig.out.getvalue()
        self.assertTrue(rig.logs())
        self.assertNotIn(SECRET_HEX, text)
        for r in rig.fx.requests:
            if "fbx-signature" in r["headers"]:
                self.assertNotIn(r["headers"]["fbx-signature"], text)


if __name__ == "__main__":
    unittest.main()
