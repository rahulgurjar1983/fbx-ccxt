import unittest

from fbx_ccxt.maker.quotes import (
    Quote,
    apart,
    ask_at,
    bid_at,
    buy_room_lots,
    crosses,
    decimal_ticks,
    equity_micro,
    ladder,
    sell_room_lots,
)

MID = 8_064_140


class Prices(unittest.TestCase):
    def test_decimal_ticks_are_exact_integers(self):
        self.assertEqual(decimal_ticks("80641.4"), 8_064_140)
        self.assertEqual(decimal_ticks("80641.40"), 8_064_140)
        self.assertEqual(decimal_ticks("1"), 100)
        for bad in ("80641.401", "-1", "1e3", "", "abc", "0.0"):
            with self.assertRaises(ValueError, msg=bad):
                decimal_ticks(bad)

    def test_bid_rounds_down_and_ask_rounds_up(self):
        self.assertEqual(bid_at(MID, 50), 8_023_819)
        self.assertEqual(ask_at(MID, 50), 8_104_461)
        self.assertLessEqual(bid_at(MID, 50) * 10_000, MID * 9_950)
        self.assertGreaterEqual(ask_at(MID, 50) * 10_000, MID * 10_050)

    def test_apart_compares_in_basis_points_of_the_second(self):
        self.assertFalse(apart(10_100, 10_000, 100))
        self.assertTrue(apart(10_101, 10_000, 100))
        self.assertTrue(apart(9_899, 10_000, 100))


class Ladder(unittest.TestCase):
    def test_levels_step_out_from_the_half_spread(self):
        quotes = ladder(MID, buy_max=10**9, sell_min=1, levels=2, lots=25, half_spread_bp=50, level_step_bp=25, buy_room=100, sell_room=100)
        self.assertEqual(quotes, [Quote("buy", bid_at(MID, 50), 25), Quote("buy", bid_at(MID, 75), 25),
                                  Quote("sell", ask_at(MID, 50), 25), Quote("sell", ask_at(MID, 75), 25)])

    def test_the_band_clips_each_side_inwards_never_across(self):
        quotes = ladder(MID, buy_max=8_000_000, sell_min=8_200_000, levels=1, lots=50, half_spread_bp=50, level_step_bp=25, buy_room=50, sell_room=50)
        self.assertEqual(quotes, [Quote("buy", 8_000_000, 50), Quote("sell", 8_200_000, 50)])

    def test_a_side_without_room_is_not_quoted(self):
        quotes = ladder(MID, buy_max=10**9, sell_min=1, levels=2, lots=25, half_spread_bp=50, level_step_bp=25, buy_room=30, sell_room=0)
        self.assertEqual(quotes, [Quote("buy", bid_at(MID, 50), 25)])

    def test_every_bid_is_below_every_ask(self):
        for mid in (101, 1_000, MID, 10**12):
            q = ladder(mid, buy_max=10**15, sell_min=1, levels=3, lots=10, half_spread_bp=1, level_step_bp=1, buy_room=99, sell_room=99)
            bids = [x.price for x in q if x.side == "buy"]
            asks = [x.price for x in q if x.side == "sell"]
            self.assertTrue(all(b < a for b in bids for a in asks), (mid, q))
            self.assertTrue(all(b >= 1 for b in bids))


class OwnOrders(unittest.TestCase):
    def test_a_buy_at_or_above_an_own_sell_crosses(self):
        own = [("sell", 100), ("buy", 90)]
        self.assertTrue(crosses("buy", 100, own))
        self.assertFalse(crosses("buy", 99, own))
        self.assertTrue(crosses("sell", 90, own))
        self.assertFalse(crosses("sell", 91, own))


class Inventory(unittest.TestCase):
    def test_buy_room_counts_live_buys_against_the_limit(self):
        self.assertEqual(buy_room_lots(btc_total=1_000_000, start_btc=1_000_000, live_buy_lots=0, limit_lots=400), 400)
        self.assertEqual(buy_room_lots(btc_total=4_500_000, start_btc=1_000_000, live_buy_lots=0, limit_lots=400), 50)
        self.assertEqual(buy_room_lots(btc_total=5_000_000, start_btc=1_000_000, live_buy_lots=0, limit_lots=400), 0)
        self.assertEqual(buy_room_lots(btc_total=1_000_000, start_btc=1_000_000, live_buy_lots=380, limit_lots=400), 20)

    def test_sell_room_counts_live_sells_and_holdings(self):
        self.assertEqual(sell_room_lots(btc_total=5_000_000, start_btc=5_000_000, live_sell_lots=0, limit_lots=400, btc_available=5_000_000), 400)
        self.assertEqual(sell_room_lots(btc_total=1_500_000, start_btc=5_000_000, live_sell_lots=0, limit_lots=400, btc_available=1_500_000), 50)
        self.assertEqual(sell_room_lots(btc_total=5_000_000, start_btc=5_000_000, live_sell_lots=0, limit_lots=400, btc_available=200_000), 20)

    def test_equity_marks_btc_at_the_mid_in_micro_usdt(self):
        self.assertEqual(equity_micro(usdt_micros=1_000_000, btc_sats=100_000_000, mid=MID), 1_000_000 + 80_641_400_000)


if __name__ == "__main__":
    unittest.main()
