import json
import os
import unittest

from fakes import MID, SATS_PER_LOT
from test_defensive_mode import HARD, SOFT, bp_from_mid, load_example, lose
from test_operating_profile import EXAMPLE, events, rig_for

from fbx_ccxt.maker.bot import EXIT_LIMIT, EXIT_STOPPED
from fbx_ccxt.maker.config import ConfigError, load, validate
from fbx_ccxt.maker.inventory import InventoryQuotes


def at_bound(test, long=True, lots=10, **changes):
    rig = rig_for(test, inventory_limit_lots=5, **changes)
    rig.at(8, lambda: setattr(rig.fx, "btc", rig.fx.btc + (lots if long else -lots) * SATS_PER_LOT))
    lose(rig, 500_000_000 if long else SOFT)
    return rig


def snapshot(rig, at, into):
    rig.at(at, lambda: into.update({o.side: o for o in rig.fx.orders.values()}))


class FarOrder(unittest.TestCase):
    def test_long_at_the_bound_keeps_one_far_bid_and_the_ask(self):
        rig = at_bound(self)
        orders = {}
        snapshot(rig, 20, orders)
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(set(orders), {"buy", "sell"})
        self.assertEqual(orders["buy"].lots, 1)
        self.assertGreaterEqual(bp_from_mid(orders["buy"].price), 47)
        self.assertLessEqual(bp_from_mid(orders["buy"].price), 50)
        self.assertLess(orders["buy"].price, MID)

    def test_short_at_the_bound_keeps_one_far_ask_and_the_bid(self):
        rig = at_bound(self, long=False)
        orders = {}
        snapshot(rig, 20, orders)
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(set(orders), {"buy", "sell"})
        self.assertEqual(orders["sell"].lots, 1)
        self.assertGreaterEqual(bp_from_mid(orders["sell"].price), 47)
        self.assertLessEqual(bp_from_mid(orders["sell"].price), 50)
        self.assertGreater(orders["sell"].price, MID)

    def test_a_nearer_resting_order_on_that_side_is_replaced_by_the_far_one(self):
        rig = at_bound(self)
        count = []
        rig.at(20, lambda: count.append(len(rig.fx.open_side("buy")) + len(rig.fx.open_side("sell"))))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertIn("inventory_bound", {e["why"] for e in events(rig, "cancelled")})
        self.assertEqual(count, [2])

    def test_the_distance_key_moves_the_price(self):
        rig = at_bound(self, defensive_far_spread_multiple=6)
        orders, default = {}, {}
        snapshot(rig, 20, orders)
        rig2 = at_bound(self)
        snapshot(rig2, 20, default)
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(rig2.run(24), EXIT_STOPPED)
        self.assertAlmostEqual(bp_from_mid(orders["buy"].price) / bp_from_mid(default["buy"].price), 1.5, delta=0.02)

    def test_past_the_extra_lots_the_side_is_withdrawn(self):
        rig = at_bound(self, lots=16, defensive_far_extra_lots=10)
        seen = []
        rig.at(20, lambda: seen.append({o.side for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(seen, [{"sell"}])

    def test_zero_extra_lots_restores_the_withdrawn_side(self):
        rig = at_bound(self, defensive_far_extra_lots=0)
        seen = []
        rig.at(20, lambda: seen.append({o.side for o in rig.fx.orders.values()}))
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(seen, [{"sell"}])

    def test_inside_the_bound_the_normal_defensive_gap_still_applies(self):
        rig = rig_for(self, inventory_limit_lots=10)
        rig.at(8, lambda: setattr(rig.fx, "btc", rig.fx.btc + 5 * SATS_PER_LOT))
        lose(rig, 400_000_000)
        orders = {}
        snapshot(rig, 20, orders)
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertLess(bp_from_mid(orders["buy"].price), 45)

    def test_the_hard_stop_still_cancels_the_far_order(self):
        rig = at_bound(self)
        lose(rig, HARD, at=14)
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        self.assertEqual(rig.fx.orders, {})

    def test_the_collar_clips_the_far_price(self):
        cfg = load_example()
        book = InventoryQuotes(cfg)
        mid = 5_000_000
        band = (mid + mid * 10 // 10_000, mid - mid * 10 // 10_000)
        bound = cfg.inventory_limit_lots * SATS_PER_LOT
        long = book.defensive_targets(0, mid, band, 10 * SATS_PER_LOT, 10_000_000_000, bound + SATS_PER_LOT)
        short = book.defensive_targets(0, mid, band, 10 * SATS_PER_LOT, 10_000_000_000, -(bound + SATS_PER_LOT))
        self.assertGreaterEqual(long["buy"].price, band[1])
        self.assertLessEqual(short["sell"].price, band[0])
        self.assertEqual((long["buy"].lots, short["sell"].lots), (1, 1))


class FarOrderSettings(unittest.TestCase):
    def test_absent_keys_take_the_defaults(self):
        c = load(EXAMPLE)
        self.assertEqual((c.defensive_far_spread_multiple, c.defensive_far_extra_lots), (4, 10))
        with open(EXAMPLE, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("defensive_far_spread_multiple = 4", text)
        self.assertIn("defensive_far_extra_lots = 10", text)

    def test_bad_values_are_refused(self):
        for changes in ({"defensive_far_spread_multiple": 1}, {"defensive_far_spread_multiple": 21},
                        {"defensive_far_extra_lots": -1}, {"defensive_far_extra_lots": 51}):
            with self.subTest(changes):
                with self.assertRaises(ConfigError):
                    validate(load_example(**changes))


if __name__ == "__main__":
    unittest.main()
