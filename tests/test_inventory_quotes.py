import json
from datetime import datetime, timezone

import unittest

from fakes import MID, SATS_PER_LOT
from test_operating_profile import events, rig_for

from fbx_ccxt.maker.bot import EXIT_STOPPED, JsonLog, Maker


class InventoryQuotes(unittest.TestCase):
    def test_repeated_fills_and_a_thin_balance_keep_both_sides_quoted(self):
        rig = rig_for(self, faucet=False)
        rig.fx.btc = 12 * SATS_PER_LOT
        seen = []

        def hit(side):
            seen.append({o.side for o in rig.fx.orders.values()})
            for order in rig.fx.open_side(side):
                rig.fx.fill(order.id, order.lots)

        for index, side in enumerate(("sell", "sell", "buy", "sell", "buy", "sell")):
            rig.at(8 + 4 * index, lambda side=side: hit(side))
        rig.at(34, lambda: seen.append({o.side for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(36), EXIT_STOPPED)
        self.assertEqual(seen, [{"buy", "sell"}] * 7)
        self.assertGreater(rig.fx.btc, 0)

    def test_a_bid_moves_far_enough_out_to_fit_the_last_affordable_lot(self):
        rig = rig_for(self, faucet=False)
        rig.fx.usdt = 7_500_000
        self.assertEqual(rig.run(10), EXIT_STOPPED)
        [bid] = rig.places("buy")
        self.assertEqual(bid["body"]["lots"], 1)
        self.assertLess(bid["body"]["price"], 7_500_000)
        self.assertGreaterEqual(bid["body"]["price"], rig.fx.band()[1])

    def test_stale_buy_interest_meets_the_soft_hourly_budget_and_wider_minimum_asks(self):
        rig = rig_for(self, faucet=False, loss_limit_usdt=1_000)
        rig.fx.btc = 1_000 * SATS_PER_LOT
        seen = []

        def hit():
            asks = rig.fx.open_side("sell")
            if len(asks) == 1 and asks[0].price <= rig.fx.band()[0]:
                order = asks[0]
                seen.append((order.price, order.lots))
                rig.fx.fill(order.id, order.lots)

        for index in range(36):
            rig.at(8 + 3 * index, hit)
        self.assertEqual(rig.run(120), EXIT_STOPPED)
        self.assertEqual(len(seen), 36)
        self.assertGreater(seen[0][1], 1)
        normal = 0
        for price, lots in seen:
            if normal >= 20:
                self.assertEqual(lots, 1)
            else:
                normal += lots
        self.assertEqual(normal, 20)
        self.assertTrue(all(a[0] < b[0] for a, b in zip(seen, seen[1:])))
        self.assertEqual(len(rig.places("sell")), 37)

    def test_reservation_price_tracks_inventory_for_both_buy_and_sell_fills(self):
        for side, sign in (("buy", -1), ("sell", 1)):
            with self.subTest(side=side):
                rig = rig_for(self, faucet=False)

                def hit():
                    for order in rig.fx.open_side(side):
                        rig.fx.fill(order.id, order.lots)

                rig.at(8, hit)
                self.assertEqual(rig.run(18), EXIT_STOPPED)
                reservations = [float(e["reservation_price"]) for e in events(rig, "quotes")]
                self.assertGreater(sign * (reservations[-1] - reservations[0]), 0)

    def test_far_from_target_the_heavy_side_is_larger_and_nearer(self):
        rig = rig_for(self, faucet=False)
        rig.fx.usdt = 100_000_000
        seen = {}
        rig.at(10, lambda: seen.update({o.side: o for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(12), EXIT_STOPPED)
        self.assertEqual(seen["buy"].lots, 1)
        self.assertGreater(seen["sell"].lots, 1)
        self.assertLess(seen["sell"].price - MID, MID - seen["buy"].price)

    def test_reserve_is_spent_on_missing_minimum_quotes_then_resting_orders_stay(self):
        rig = rig_for(self, faucet=False, place_budget_day=2, place_budget_burst=6, state_every_ms=1_000)
        rig.fx.usdt = rig.fx.btc * MID // SATS_PER_LOT
        observed = []

        def hit():
            [ask] = rig.fx.open_side("sell")
            rig.fx.fill(ask.id, ask.lots)

        rig.at(8, hit)
        rig.at(14, lambda: observed.extend((o.id, o.lots) for o in rig.fx.open_side("sell")))
        rig.at(14, lambda: setattr(rig.outside, "mid", MID - MID * 20 // 10_000))
        rig.at(18, lambda: observed.extend((o.id, o.lots) for o in rig.fx.open_side("sell")))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(len(observed), 2)
        self.assertEqual(observed[0], observed[1])
        self.assertEqual(observed[0][1], 1)
        self.assertIn("minimum_quotes", {e["place_budget_status"] for e in events(rig, "state")})

    def test_the_burst_cannot_use_more_than_the_reserved_minimum_orders(self):
        rig = rig_for(self, faucet=False, place_budget_day=24, place_budget_burst=2, reserve_places=1, state_every_ms=1_000)

        def hit_both():
            for order in list(rig.fx.orders.values()):
                rig.fx.fill(order.id, order.lots)

        rig.at(8, hit_both)
        self.assertEqual(rig.run(18), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), 3)
        self.assertEqual(rig.places()[-1]["body"]["lots"], 1)
        self.assertIn("paced", {e["place_budget_status"] for e in events(rig, "state")})

    def test_hourly_pressure_survives_restart_and_resets_at_the_hour(self):
        rig = rig_for(self, faucet=False)
        rig.fx.btc = 1_000 * SATS_PER_LOT
        def hit():
            for order in rig.fx.open_side("sell"):
                rig.fx.fill(order.id, order.lots)

        for index in range(12):
            rig.at(8 + 3 * index, hit)
        self.assertEqual(rig.run(46), EXIT_STOPPED)
        before = rig.places("sell")[-1]["body"]
        self.assertEqual(before["lots"], 1)
        rig.maker = Maker(rig.cfg, rig.client, rig.outside, rig.clock, JsonLog(rig.out, rig.clock), rig.stop_requested)
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        after = rig.places("sell")[-1]["body"]
        self.assertEqual(after["lots"], 1)
        self.assertGreaterEqual(after["price"], before["price"])
        rig.clock.advance_ms(3_600_000)
        rig.maker = Maker(rig.cfg, rig.client, rig.outside, rig.clock, JsonLog(rig.out, rig.clock), rig.stop_requested)
        self.assertEqual(rig.run(8), EXIT_STOPPED)
        reset = rig.places("sell")[-1]["body"]
        self.assertGreater(reset["lots"], 1)
        self.assertLess(reset["price"], after["price"])

    def test_faucet_claims_with_full_balances_and_does_not_pull_at_midnight(self):
        rig = rig_for(self, faucet=True, state_every_ms=1_000)
        rig.clock.us = int(datetime(2027, 1, 15, 23, 59, 45, tzinfo=timezone.utc).timestamp()) * 1_000_000
        rig.at(15, lambda: setattr(rig.fx, "faucet_used", False))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(rig.fx.faucet_claims, 2)
        self.assertEqual(len(rig.fx.paths("DELETE", "/v1/orders")), 1)
        state = events(rig, "state")[-1]
        self.assertEqual(state["faucet_next_ms"], int(datetime(2027, 1, 17, tzinfo=timezone.utc).timestamp()) * 1000)
        self.assertGreater(state["btc_sats"], 10_000_000)
        self.assertGreater(state["usdt_micros"], 10_000_000_000)
        with open(rig.cfg.state_file, encoding="utf-8") as source:
            self.assertEqual(json.load(source)["faucet"], 1)

    def test_a_sell_during_the_claim_does_not_consume_the_faucet_credit(self):
        rig = rig_for(self, faucet=True, state_every_ms=1_000)
        rig.clock.us = int(datetime(2027, 1, 15, 23, 59, 45, tzinfo=timezone.utc).timestamp()) * 1_000_000
        route = rig.fx.route

        def fill_before_credit(method, target, path, raw, parsed, headers):
            if path == "/v1/faucet" and rig.fx.faucet_claims == 1:
                [ask] = rig.fx.open_side("sell")
                rig.fx.fill(ask.id, ask.lots)
            return route(method, target, path, raw, parsed, headers)

        rig.fx.route = fill_before_credit
        rig.at(15, lambda: setattr(rig.fx, "faucet_used", False))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(len(events(rig, "faucet_settled")), 2)
        self.assertEqual(events(rig, "faucet_settled")[-1]["btc_sats"], 10_000_000)
        self.assertLess(abs(events(rig, "state")[-1]["loss_micro"]), 1_000_000)

    def test_faucet_retries_a_transient_refusal_when_low(self):
        rig = rig_for(self, faucet=True)
        rig.fx.usdt = rig.fx.btc = 0
        rig.fx.force("POST", "/v1/faucet", 503, {"code": "unavailable", "outcome": "not_applied"}, {"Retry-After": "2"})
        self.assertEqual(rig.run(12), EXIT_STOPPED)
        claims = rig.fx.paths("POST", "/v1/faucet")
        self.assertEqual(len(claims), 2)
        self.assertGreaterEqual(claims[1]["at"] - claims[0]["at"], 2_000)
        self.assertEqual({r["body"]["side"] for r in rig.places()}, {"buy", "sell"})
