import json
import unittest

from fakes import MID, FakeClock
from test_examples import StubPilot, run

from examples import agent_loop


class LeaderboardStub(StubPilot):
    def route(self, method, target, path, body, parsed, headers):
        if method == "GET" and path == "/v1/leaderboard":
            return self.answer(200, {"challenge": {"this_week": {"ahead": 0, "behind": 1, "bot": {"pnl": "3.11"}}}})
        return super().route(method, target, path, body, parsed, headers)


def scripted(*answers):
    seen = []
    it = iter(answers)

    def think(prompt):
        seen.append(prompt)
        return next(it)

    think.seen = seen
    return think


class AgentLoop(unittest.TestCase):
    def go(self, think, rounds):
        clock = FakeClock()
        pilot = LeaderboardStub(clock)
        result, text = run(agent_loop.main, base="http://127.0.0.1:1", rounds=rounds, think=think, transport=pilot, clock=clock)
        self.assertEqual(result, 0)
        return pilot, text

    def test_the_model_sees_the_market_and_the_bot_score_and_its_quote_is_placed_around_the_reference(self):
        think = scripted('Sure: {"action": "quote", "bid_bp": 20, "ask_bp": 30, "lots": 5}')
        pilot, _ = self.go(think, 1)
        self.assertIn("bot_pnl_usdt", think.seen[0])
        self.assertIn("3.11", think.seen[0])
        placed = pilot.paths("POST", "/v1/orders")
        self.assertEqual([(r["body"]["side"], r["body"]["lots"]) for r in placed], [("buy", 5), ("sell", 5)])
        self.assertEqual(placed[0]["body"]["price"], MID - MID * 20 // 10_000)
        self.assertEqual(placed[1]["body"]["price"], MID + MID * 30 // 10_000)

    def test_an_answer_that_is_not_a_valid_plan_places_nothing(self):
        for bad in ("I think we should buy", '{"action": "quote", "bid_bp": "x", "ask_bp": 1, "lots": 1}', '{"action": "market_buy"}', "{"):
            pilot, _ = self.go(scripted(bad), 1)
            self.assertEqual(pilot.paths("POST", "/v1/orders"), [], bad)

    def test_a_plan_outside_the_limits_is_clamped(self):
        pilot, _ = self.go(scripted('{"action": "quote", "bid_bp": 0, "ask_bp": 9999, "lots": 500}'), 1)
        placed = pilot.paths("POST", "/v1/orders")
        self.assertEqual(placed[0]["body"]["lots"], agent_loop.MAX_LOTS)
        self.assertEqual(placed[0]["body"]["price"], MID - MID * agent_loop.MIN_BP // 10_000)
        self.assertEqual(placed[1]["body"]["price"], MID + MID * agent_loop.MAX_BP // 10_000)

    def test_each_turn_replaces_the_last_quotes_and_the_run_ends_with_nothing_open(self):
        quote = json.dumps({"action": "quote", "bid_bp": 15, "ask_bp": 15, "lots": 3})
        pilot, _ = self.go(scripted(quote, '{"action": "hold"}', quote), 3)
        self.assertEqual(len(pilot.paths("POST", "/v1/orders")), 4)
        self.assertEqual(pilot.orders, {})

    def test_the_default_offline_think_quotes_without_any_model(self):
        clock = FakeClock()
        pilot = LeaderboardStub(clock)
        run(agent_loop.main, base="http://127.0.0.1:1", rounds=1, transport=pilot, clock=clock)
        self.assertEqual(len(pilot.paths("POST", "/v1/orders")), 2)


if __name__ == "__main__":
    unittest.main()
