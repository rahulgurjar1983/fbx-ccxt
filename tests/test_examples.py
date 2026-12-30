import contextlib
import io
import json
import unittest

from fakes import GENERATION, KEY_ID, MID, SECRET_HEX, FakeClock, FakeExchange

from examples import beat_the_bot, hello_fill


class StubPilot(FakeExchange):
    def __init__(self, *args, guests=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.guests = guests
        self.history = []
        self.guest_calls = 0

    def route(self, method, target, path, body, parsed, headers):
        if method == "POST" and path == "/v1/guest":
            self.guest_calls += 1
            if not self.guests:
                return self.refuse(429, "faucet_rate", extra={"signup": "/#signup"})
            return self.answer(200, {"id": KEY_ID, "secret": SECRET_HEX})
        if method == "GET" and path == "/v1/book":
            return self.answer(200, {"as_of": None, "asks": [{"price": MID + 100, "size": "1"}], "bids": [{"price": MID - 100, "size": "1"}]})
        if method == "GET" and path == "/v1/history":
            return self.answer(200, {"entries": self.history, "next": {"gen": GENERATION, "seq": 1 + len(self.history)}})
        return super().route(method, target, path, body, parsed, headers)

    def place(self, b):
        answer = super().place(b)
        if answer[0] == 200 and b["tif"] == "ioc":
            order = json.loads(answer[2])["order"]
            self.fill(order, b["lots"])
            self.history.append({"position": {"gen": GENERATION, "seq": 5}, "time": "t", "kind": "fill",
                                 "body": {"order": order, "lots": b["lots"], "price": MID + 100, "fee": 4000}})
        return answer


def run(function, **kwargs):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(**kwargs)
    return result, out.getvalue()


class HelloFill(unittest.TestCase):
    def test_a_guest_key_buys_one_order_and_sees_its_fill(self):
        clock = FakeClock()
        pilot = StubPilot(clock)
        result, text = run(hello_fill.main, base="http://127.0.0.1:1", transport=pilot, clock=clock)
        self.assertEqual(result, 0)
        self.assertEqual(pilot.guest_calls, 1)
        placed = pilot.paths("POST", "/v1/orders")
        self.assertEqual(len(placed), 1)
        self.assertEqual((placed[0]["body"]["side"], placed[0]["body"]["tif"], placed[0]["body"]["lots"]), ("buy", "ioc", 10))
        self.assertGreaterEqual(placed[0]["body"]["price"], MID + 100)
        self.assertIn("filled 10 lots", text)

    def test_a_used_guest_allowance_points_to_sign_up(self):
        clock = FakeClock()
        pilot = StubPilot(clock, guests=False)
        with self.assertRaises(SystemExit) as stop:
            run(hello_fill.main, base="http://127.0.0.1:1", transport=pilot, clock=clock)
        self.assertIn("#signup", str(stop.exception))
        self.assertEqual(pilot.paths("POST", "/v1/orders"), [])


class BeatTheBot(unittest.TestCase):
    def test_it_quotes_both_sides_around_the_reference_and_cancels_on_exit(self):
        clock = FakeClock()
        pilot = StubPilot(clock)
        result, text = run(beat_the_bot.main, base="http://127.0.0.1:1", rounds=3, transport=pilot, clock=clock)
        self.assertEqual(result, 0)
        placed = pilot.paths("POST", "/v1/orders")
        self.assertEqual([r["body"]["side"] for r in placed], ["buy", "sell"])
        self.assertLess(placed[0]["body"]["price"], MID)
        self.assertGreater(placed[1]["body"]["price"], MID)
        self.assertEqual(pilot.orders, {})
        self.assertEqual(pilot.self_trade_refusals, 0)

    def test_it_requotes_when_the_reference_moves_and_not_otherwise(self):
        clock = FakeClock()
        pilot = StubPilot(clock)
        clock.hooks.append(lambda: setattr(pilot, "reference", MID + MID // 100) if len(pilot.paths("GET", "/v1/markets")) >= 3 else None)
        run(beat_the_bot.main, base="http://127.0.0.1:1", rounds=5, transport=pilot, clock=clock)
        placed = pilot.paths("POST", "/v1/orders")
        self.assertEqual(len(placed), 4)
        self.assertGreater(placed[2]["body"]["price"], placed[0]["body"]["price"])

    def test_it_stops_at_its_order_budget(self):
        clock = FakeClock()
        pilot = StubPilot(clock)
        old = beat_the_bot.MAX_ORDERS
        beat_the_bot.MAX_ORDERS = 2
        try:
            clock.hooks.append(lambda: setattr(pilot, "reference", pilot.reference + 10_000))
            run(beat_the_bot.main, base="http://127.0.0.1:1", rounds=6, transport=pilot, clock=clock)
        finally:
            beat_the_bot.MAX_ORDERS = old
        self.assertEqual(len(pilot.paths("POST", "/v1/orders")), 2)


if __name__ == "__main__":
    unittest.main()
