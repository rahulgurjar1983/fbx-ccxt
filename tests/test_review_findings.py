import json
import os
import tempfile
import unittest

from test_operating_profile import EXAMPLE, moved, rig_for

from fbx_ccxt.maker.__main__ import host_problem
from fbx_ccxt.maker.bot import EXIT_FAULT, EXIT_LIMIT, EXIT_STOPPED, JsonLog, Maker
from fbx_ccxt.maker.config import ConfigError, load, sweep_settings
from fbx_ccxt.maker.sweep import sweep

UNIT = os.path.join(os.path.dirname(EXAMPLE), "fbx-maker.service")


class Exposure(unittest.TestCase):
    def test_a_queued_cancel_keeps_its_funds_reserved_until_the_outcome(self):
        rig = rig_for(self, faucet=False)
        rig.at(8, rig.fx.seal_all)
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(11)))
        seen = []
        rig.at(14, lambda: seen.extend(rig.fx.open_side("sell")))
        rig.at(15, rig.fx.outcome)
        self.assertEqual(rig.run(24), EXIT_STOPPED)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].cancel_queued)
        self.assertEqual(rig.fx.max_side_seen, 1)
        self.assertEqual(len(rig.places("sell")), 2)

    def test_an_outage_that_continues_pulls_orders_placed_between_two_failures(self):
        rig = rig_for(self)
        rig.at(8, lambda: rig.fx.force("GET", "/v1/markets", 502, {}, times=1))
        place, taken = rig.fx.place, []

        def failing(body):
            if rig.clock.now_ms() >= start + 8_000:
                taken.append(body)
                if len(taken) == 2:
                    rig.fx.force("GET", "/v1/orders/open", 502, {}, times=50)
                    return rig.fx.refuse(503, "unavailable", extra={"outcome": "not_applied"})
            return place(body)

        start = rig.clock.now_ms()
        rig.fx.place = failing
        seen = {}
        rig.at(20, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(120), EXIT_STOPPED)
        self.assertEqual(len(taken), 4)
        self.assertEqual(seen["during"], {})


    def test_a_lost_order_does_not_rest_through_a_continuing_outage(self):
        rig = rig_for(self)
        rig.at(8, lambda: rig.fx.force("GET", "/v1/markets", 502, {}, times=1))
        start = rig.clock.now_ms()
        place = rig.fx.place

        def lost(body):
            answer = place(body)
            if rig.clock.now_ms() >= start + 8_000:
                rig.fx.place = place
                rig.fx.force("GET", "/v1/markets", 502, {}, times=50)
                return rig.fx.refuse(503, "records_unavailable_pending", extra={"outcome": "unknown"})
            return answer

        rig.fx.place = lost
        seen = {}
        rig.at(18, lambda: seen.setdefault("during", dict(rig.fx.orders)))
        self.assertEqual(rig.run(120), EXIT_STOPPED)
        self.assertEqual(seen["during"], {})


class Budget(unittest.TestCase):
    def test_an_accepted_order_whose_answer_is_lost_still_costs_its_place(self):
        rig = rig_for(self)
        rig.at(8, lambda: setattr(rig.outside, "mid", moved(11)))
        rig.at(8, lambda: setattr(rig.fx, "lose_next", ("POST", "/v1/orders")))
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        with open(rig.cfg.state_file, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["places"], len(rig.fx.client_ids))

    def test_one_change_never_spends_a_place_it_does_not_have(self):
        rig = rig_for(self, faucet=False, place_budget_day=2, reserve_places=1, place_budget_burst=6, state_every_ms=1_000)
        rig.at(10, lambda: [rig.fx.fill(o.id, o.lots) for o in list(rig.fx.orders.values())])
        self.assertEqual(rig.run(20), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), 3)
        self.assertEqual(rig.places()[-1]["body"]["lots"], 1)
        self.assertIn("exhausted", {e.get("place_budget_status") for e in rig.logs() if e["event"] == "state"})
    def test_the_exchanges_order_limit_pause_survives_a_restart(self):
        rig = rig_for(self)
        rig.fx.force("POST", "/v1/orders", 409, {"code": "too_many_orders", "message": "m"}, times=1)
        self.assertEqual(rig.run(60), EXIT_STOPPED)
        rig.maker = Maker(rig.cfg, rig.client, rig.outside, rig.clock, JsonLog(rig.out, rig.clock), rig.stop_requested)
        self.assertEqual(rig.run(1_200), EXIT_STOPPED)
        self.assertEqual(len(rig.places()), 1)


class Stopping(unittest.TestCase):
    def test_a_loss_stop_stays_final_when_the_state_cannot_be_saved(self):
        rig = rig_for(self)

        def full():
            raise OSError("no space left")

        rig.at(8, lambda: (setattr(rig.fx, "usdt", rig.fx.usdt - 901_000_000), setattr(rig.maker, "save_day", full)))
        self.assertEqual(rig.run(20), EXIT_LIMIT)
        self.assertEqual(rig.fx.orders, {})


class Sweep(unittest.TestCase):
    def swept(self, rig):
        return sweep(rig.client, rig.clock, JsonLog(rig.out, rig.clock), 60_000)

    def test_it_cancels_even_when_open_orders_cannot_be_read(self):
        rig = rig_for(self)
        rig.fx.add_order("buy", 7_000_000, 5)
        rig.fx.force("GET", "/v1/orders/open", 502, {}, times=10**6)
        self.assertEqual(self.swept(rig), EXIT_FAULT)
        self.assertEqual(rig.fx.orders, {})

    def test_it_asks_once_for_an_order_whose_cancel_is_queued(self):
        rig = rig_for(self)
        rig.fx.add_order("buy", 7_000_000, 5)
        rig.fx.seal_all()
        self.assertEqual(self.swept(rig), EXIT_FAULT)
        self.assertEqual(len(rig.fx.paths("DELETE", "/v1/orders")), 1)

    def test_a_broken_quoting_setting_does_not_disable_it(self):
        with tempfile.TemporaryDirectory() as d, open(EXAMPLE, encoding="utf-8") as f:
            path = os.path.join(d, "maker.toml")
            with open(path, "w", encoding="utf-8") as out:
                out.write(f.read().replace("risk_gamma = 20", "risk_gamma = 0"))
            with self.assertRaises(ConfigError):
                load(path)
            self.assertEqual(sweep_settings(path), ("https://pilot.fbatchex.com", "/home/fbxmaker/.config/fbx-maker/key.json"))

    def test_the_unit_sweeps_with_the_settings_the_bot_started_with(self):
        with open(UNIT, encoding="utf-8") as f:
            unit = f.readlines()
        lines = dict(line.strip().split("=", 1) for line in unit if "=" in line)
        running = "%t/fbx-maker/running.toml"
        checkout = "%t/fbx-maker/checkout"
        self.assertTrue(any(line.startswith("ExecStartPre=") and line.rstrip().endswith(running) for line in unit))
        self.assertTrue(any(line.startswith("ExecStartPre=") and line.rstrip().endswith(checkout) for line in unit))
        self.assertIn(checkout, lines["ExecStart"])
        self.assertIn(checkout, lines["ExecStopPost"])
        self.assertIn(running, lines["ExecStart"])
        self.assertIn(running, lines["ExecStopPost"])
        self.assertEqual(lines["RuntimeDirectory"], "fbx-maker")


class HostGate(unittest.TestCase):
    def test_it_needs_a_working_watchdog_meant_for_this_process(self):
        good = {"NOTIFY_SOCKET": "/run/x", "WATCHDOG_USEC": "120000000", "WATCHDOG_PID": "7"}
        self.assertIsNone(host_problem(good, 7, True))
        for env, pid, ready in (({**good, "NOTIFY_SOCKET": ""}, 7, True), ({**good, "WATCHDOG_USEC": "0"}, 7, True), ({**good, "WATCHDOG_USEC": "x"}, 7, True),
                                (good, 8, True), (good, 7, False)):
            self.assertIsNotNone(host_problem(env, pid, ready))


if __name__ == "__main__":
    unittest.main()
