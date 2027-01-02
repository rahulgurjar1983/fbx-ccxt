import contextlib
import io
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from fakes import MID
from house_fakes import Rig

from fbx_ccxt.house import momentum, reverter
from fbx_ccxt.house.__main__ import main
from fbx_ccxt.house.base import due_ms
from fbx_ccxt.maker.quotes import ask_at, bid_at

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(ROOT, "deploy")
THRESHOLD_TICKS = 24_192


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def jump(rig, ticks, at_s=600):
    rig.at(at_s, lambda: setattr(rig.fx, "outside", MID + ticks))


def run_jump(test, ticks, run_s=660, setup=None, **changes):
    rig = Rig(test, "momentum", **changes)
    if setup:
        setup(rig)
    jump(rig, ticks)
    rig.run(run_s)
    return rig


class MomentumRule(unittest.TestCase):
    def test_a_move_exactly_at_the_threshold_sends_nothing(self):
        self.assertEqual(run_jump(self, THRESHOLD_TICKS).places(), [])

    def test_a_move_of_exactly_the_threshold_in_basis_points_sends_nothing_and_one_tick_more_sends(self):
        for ticks, orders in ((15_000, 0), (15_001, 1)):
            rig = Rig(self, "momentum")
            rig.fx.outside = 5_000_000
            rig.at(600, lambda: setattr(rig.fx, "outside", 5_000_000 + ticks))
            rig.run(660)
            self.assertEqual(len(rig.places()), orders)

    def test_one_tick_over_the_threshold_sends_one_buy_through_the_reference(self):
        rig = run_jump(self, THRESHOLD_TICKS + 1)
        self.assertEqual(rig.places(), [{"client_id": rig.places()[0]["client_id"], "side": "buy", "price": ask_at(MID, 20), "lots": 1, "tif": "ioc"}])

    def test_a_fall_over_the_threshold_sells_through_the_reference(self):
        rig = run_jump(self, -(THRESHOLD_TICKS + 1))
        self.assertEqual([(p["side"], p["price"], p["lots"]) for p in rig.places()], [("sell", bid_at(MID, 20), 1)])

    def test_size_grows_with_the_move_and_stops_at_three_lots(self):
        sizes = [run_jump(self, ticks).places()[0]["lots"] for ticks in (48_385, 72_578, 200_000)]
        self.assertEqual(sizes, [2, 3, 3])

    def test_the_limit_is_clipped_into_the_accepted_band(self):
        rig = Rig(self, "momentum")
        rig.fx.collar_bp = 10
        jump(rig, 100_000)
        rig.run(660)
        self.assertEqual(rig.places()[0]["price"], rig.fx.band()[0])

    def test_not_a_full_lookback_yet_sends_nothing(self):
        rig = Rig(self, "momentum")
        rig.fx.outside = MID + 100_000
        rig.run(300)
        self.assertEqual(rig.places(), [])

    def test_a_stale_outside_price_sends_nothing(self):
        rig = Rig(self, "momentum")
        rig.fx.outside_age_ms = 60_000
        jump(rig, 100_000)
        rig.run(660)
        self.assertEqual(rig.places(), [])
        self.assertIn("outside_stale", [line.get("why") for line in rig.logs("skip")])

    def test_a_missing_outside_price_or_reference_sends_nothing(self):
        for change in (lambda fx: setattr(fx, "with_outside", False), lambda fx: setattr(fx, "outside_reason", "feed_down"), lambda fx: setattr(fx, "reference", None)):
            rig = Rig(self, "momentum")
            change(rig.fx)
            jump(rig, 100_000)
            rig.run(660)
            self.assertEqual(rig.places(), [])

    def test_the_position_bound_refuses_a_buy_but_not_a_sell(self):
        def long(rig):
            rig.at(300, lambda: rig.trade(10))
        self.assertEqual(run_jump(self, 100_000, setup=long).places(), [])
        self.assertEqual(len(run_jump(self, -100_000, setup=long).places()), 1)

    def test_a_pause_of_five_minutes_between_orders(self):
        rig = run_jump(self, 100_000, run_s=900)
        self.assertEqual(len(rig.places()), 1)

    def test_no_more_orders_than_the_daily_cap(self):
        rig = Rig(self, "momentum", max_orders_day=1, cooldown_min=1)
        jump(rig, 100_000)
        rig.at(660, lambda: setattr(rig.fx, "outside", MID + 200_000))
        rig.run(900)
        self.assertEqual(len(rig.places()), 1)

    def test_over_the_loss_limit_cancels_everything_and_sends_nothing(self):
        def lose(rig):
            rig.at(300, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 26_000_000))
        rig = run_jump(self, 100_000, setup=lose)
        self.assertEqual(rig.places(), [])
        self.assertTrue(rig.cancel_alls())
        self.assertEqual(rig.logs("loss_stop")[0]["limit_usdt"], 25)

    def test_under_the_loss_limit_still_trades(self):
        def lose(rig):
            rig.at(300, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 24_000_000))
        self.assertEqual(len(run_jump(self, 100_000, setup=lose).places()), 1)

    def test_a_dry_run_prints_the_order_and_sends_none(self):
        rig = Rig(self, "momentum", dry=True)
        jump(rig, 100_000)
        rig.run(660)
        self.assertEqual(rig.places(), [])
        self.assertEqual(rig.logs("would_place")[0]["side"], "buy")

    def test_five_errors_in_a_row_stop_cleanly(self):
        rig = Rig(self, "momentum")
        rig.fx.force("GET", "/v1/balance", 503, {"code": "down", "message": "down"}, times=50)
        self.assertEqual(rig.run(600), 3)
        self.assertTrue(rig.cancel_alls())

    def test_a_success_resets_the_error_count(self):
        rig = Rig(self, "momentum")
        rig.fx.force("GET", "/v1/balance", 503, {"code": "down", "message": "down"}, times=4)
        self.assertEqual(rig.run(600), 0)

    def test_the_stop_file_cancels_and_exits_zero(self):
        rig = Rig(self, "momentum")
        rig.at(90, lambda: open(rig.cfg.stop_file, "w").close())
        self.assertEqual(rig.run(300), 0)
        self.assertTrue(rig.cancel_alls())


def quotes(rig):
    return sorted((o.side, o.price, o.lots) for o in rig.final.values())


class ReverterRule(unittest.TestCase):
    def test_it_rests_a_bid_and_an_ask_half_a_percent_from_the_reference(self):
        rig = Rig(self, "reverter")
        rig.run(70)
        self.assertEqual(quotes(rig), [("buy", bid_at(MID, 50), 2), ("sell", ask_at(MID, 50), 2)])

    def test_long_at_the_bound_drops_the_bid_and_pulls_the_ask_in(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: rig.trade(6))
        rig.run(200)
        self.assertEqual(quotes(rig), [("sell", ask_at(MID, 35), 2)])

    def test_short_at_the_bound_mirrors_it(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: rig.trade(-6))
        rig.run(200)
        self.assertEqual(quotes(rig), [("buy", bid_at(MID, 35), 2)])

    def test_inside_the_bound_both_sides_rest_and_the_reducing_one_is_nearer(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: rig.trade(4))
        rig.run(200)
        self.assertEqual(quotes(rig), [("buy", bid_at(MID, 50), 2), ("sell", ask_at(MID, 35), 2)])

    def test_it_moves_its_quotes_when_the_reference_moves_and_not_for_a_small_move(self):
        rig = Rig(self, "reverter")
        placed = []
        rig.at(65, lambda: setattr(rig.fx, "reference", MID * 10_003 // 10_000))
        rig.at(115, lambda: placed.append(len(rig.places())))
        rig.at(125, lambda: setattr(rig.fx, "reference", MID * 10_040 // 10_000))
        rig.run(260)
        moved = MID * 10_040 // 10_000
        self.assertEqual(placed, [2])
        self.assertEqual(quotes(rig), [("buy", bid_at(moved, 50), 2), ("sell", ask_at(moved, 50), 2)])

    def test_a_large_rise_never_crosses_its_own_ask(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: setattr(rig.fx, "reference", MID * 10_100 // 10_000))
        rig.run(200)
        self.assertEqual(rig.fx.self_trade_refusals, 0)
        self.assertEqual(len(rig.final), 2)

    def test_a_stray_order_is_cancelled_at_the_start(self):
        rig = Rig(self, "reverter")
        rig.fx.add_order("buy", MID - 5_000, 5)
        rig.run(70)
        self.assertEqual(len(rig.final), 2)

    def test_no_reference_cancels_everything(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: setattr(rig.fx, "reference", None))
        rig.run(200)
        self.assertEqual(rig.final, {})

    def test_the_daily_lot_cap_cancels_and_idles(self):
        rig = Rig(self, "reverter", day_lots_limit=3)
        rig.at(65, lambda: rig.trade(4))
        rig.run(200)
        self.assertEqual(rig.final, {})
        self.assertEqual(len(rig.places()), 2)

    def test_over_the_loss_limit_cancels_and_stays_out(self):
        rig = Rig(self, "reverter")
        rig.at(65, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 26_000_000))
        rig.run(200)
        self.assertEqual(rig.final, {})
        self.assertEqual(len(rig.places()), 2)

    def test_a_dry_run_sends_no_order(self):
        rig = Rig(self, "reverter", dry=True)
        rig.run(70)
        self.assertEqual(rig.places(), [])
        self.assertEqual({line["side"] for line in rig.logs("would_place")}, {"buy", "sell"})

    def test_stop_cancels_everything(self):
        rig = Rig(self, "reverter")
        self.assertEqual(rig.run(70), 0)
        self.assertEqual(rig.fx.orders, {})


class Timing(unittest.TestCase):
    def test_different_seeds_choose_different_seconds(self):
        one = [due_ms(1, m, 3, 57) % 60_000 for m in range(30)]
        two = [due_ms(2, m, 3, 57) % 60_000 for m in range(30)]
        self.assertGreaterEqual(sum(a != b for a, b in zip(one, two)), 27)
        self.assertTrue(all(3_000 <= ms <= 57_000 for ms in one + two))
        self.assertEqual(one, [due_ms(1, m, 3, 57) % 60_000 for m in range(30)])

    def test_two_running_agents_with_different_seeds_act_at_different_seconds(self):
        seconds = []
        for kind, seed in (("momentum", 1), ("reverter", 2)):
            rig = Rig(self, kind, seed=seed)
            rig.run(400)
            seconds.append([line["at_ms"] % 60_000 for line in rig.logs("tick")])
        self.assertGreaterEqual(len(seconds[0]), 5)
        self.assertNotEqual(seconds[0], seconds[1])


class Settings(unittest.TestCase):
    def test_the_example_settings_load(self):
        momentum.load(os.path.join(DEPLOY, "momentum.example.toml"))
        reverter.load(os.path.join(DEPLOY, "reverter.example.toml"))

    def test_the_two_agents_get_different_seeds_and_accounts(self):
        one, two = momentum.load(os.path.join(DEPLOY, "momentum.example.toml")), reverter.load(os.path.join(DEPLOY, "reverter.example.toml"))
        self.assertNotEqual(one.seed, two.seed)
        self.assertNotEqual(one.key_file, two.key_file)

    def test_a_setting_outside_its_cap_is_refused(self):
        base = {"base_url": "https://pilot.fbatchex.com", "environment": "certification", "key_file": "k", "state_file": "s", "stop_file": "t", "seed": 1}
        for module, change in ((momentum, {"max_lots": 4}), (momentum, {"through_bp": 21}), (momentum, {"environment": "production"}),
                               (reverter, {"lots": 4}), (reverter, {"min_quote_bp": 60}), (reverter, {"requote_bp": 11}), (reverter, {"min_quote_bp": 30})):
            with self.assertRaises(momentum.ConfigError, msg=str(change)):
                module.validate(module.Config(**{**base, **change}))

    def test_momentum_cannot_reach_the_reverter_with_the_defaults(self):
        m, r = momentum.Config, reverter.Config
        fields = lambda c, n: c.__dataclass_fields__[n].default
        self.assertLess(fields(m, "through_bp") + fields(r, "requote_bp"), fields(r, "min_quote_bp"))

    def test_unknown_setting_is_refused(self):
        path = os.path.join(Rig(self, "momentum").dir.name, "x.toml")
        with open(path, "w") as f:
            f.write('nonsense = 1\n')
        with self.assertRaises(momentum.ConfigError):
            momentum.load(path)


class PublicNames(unittest.TestCase):
    def start(self, rig, kind, public_name=None):
        cfg = rig.cfg
        stop_file = Path(cfg.stop_file)
        stop_file.unlink(missing_ok=True)
        rig.at(90, stop_file.touch)
        path = Path(rig.dir.name, "house.toml")
        values = {"base_url": cfg.base_url, "environment": cfg.environment, "key_file": cfg.key_file,
                  "state_file": cfg.state_file, "stop_file": cfg.stop_file, "seed": cfg.seed}
        if public_name is not None:
            values["public_name"] = public_name
        path.write_text("".join(f"{key} = {json.dumps(value)}\n" for key, value in values.items()))
        out = io.StringIO()
        with (patch("fbx_ccxt.house.__main__.UrllibTransport", return_value=rig.fx),
              patch("fbx_ccxt.house.__main__.signal.signal"),
              patch.dict(os.environ, {"NOTIFY_SOCKET": ""}), contextlib.redirect_stdout(out)):
            code = main([kind, "--config", str(path)], rig.clock)
        self.assertEqual(code, 0, out.getvalue())
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def leaderboard_requests(self, rig):
        return [(r["method"], r["body"]) for r in rig.fx.paths(path="/v1/leaderboard/me")]

    def test_each_strategy_sets_both_public_names_by_default(self):
        for kind in ("momentum", "reverter"):
            with self.subTest(kind=kind):
                rig = Rig(self, kind)
                self.start(rig, kind)
                name = f"house-{kind}"
                self.assertEqual(self.leaderboard_requests(rig), [("GET", None), ("POST", {"name": name})])
                self.assertEqual(rig.fx.leaderboard_name, name)
                self.assertEqual(rig.fx.agent_profile["name"], name)
                self.assertEqual(rig.fx.agent_profile["model"], "rule-based, operator's house agent")

    def test_a_configured_name_updates_both_profiles_without_rewriting_the_matching_board_name(self):
        rig = Rig(self, "reverter")
        rig.fx.leaderboard_hidden = True
        name = "quiet-reverter"
        self.start(rig, "reverter", name)
        profile = rig.fx.agent_profile
        self.assertEqual(profile["name"], name)
        self.start(rig, "reverter", name)
        self.assertEqual(self.leaderboard_requests(rig), [("GET", None), ("POST", {"name": name}), ("GET", None)])
        self.assertEqual(rig.fx.agent_profile, profile)
        self.assertTrue(rig.fx.leaderboard_hidden)

    def test_a_refusal_logs_once_and_leaves_the_other_profile_and_trading_available(self):
        for method, path in (("GET", "/v1/leaderboard/me"), ("POST", "/v1/leaderboard/me"), ("POST", "/v1/account/agent")):
            with self.subTest(method=method, path=path):
                rig = Rig(self, "reverter")
                code = "unavailable" if method == "GET" else "name_taken"
                rig.fx.force(method, path, 503 if method == "GET" else 409, {"code": code})
                lines = self.start(rig, "reverter")
                refusals = [line for line in lines if code in line.get("why", "")]
                self.assertEqual(len(refusals), 1, lines)
                self.assertTrue(rig.places())
                if path == "/v1/account/agent":
                    self.assertEqual(rig.fx.leaderboard_name, "house-reverter")
                    self.assertIsNone(rig.fx.agent_profile)
                else:
                    self.assertEqual(rig.fx.agent_profile["name"], "house-reverter")
                    self.assertEqual(rig.fx.leaderboard_name, "trader-test")
                if method == "GET":
                    self.assertEqual(self.leaderboard_requests(rig), [("GET", None)])


class Status(unittest.TestCase):
    def status(self, rig, kind):
        out = io.StringIO()
        path = os.path.join(rig.dir.name, "house.toml")
        with open(path, "w") as f:
            f.write(f'base_url = "http://127.0.0.1:8080"\nenvironment = "local"\nkey_file = "k"\nstate_file = "{rig.cfg.state_file}"\nstop_file = "s"\nseed = 1\n')
        with contextlib.redirect_stdout(out):
            code = main([kind, "--config", path, "--status"], rig.clock)
        return code, out.getvalue()

    def test_status_says_no_state_then_active_then_stopped(self):
        rig = Rig(self, "momentum")
        statuses = []
        rig.at(1, lambda: statuses.append(self.status(rig, "momentum")))
        rig.at(75, lambda: statuses.append(self.status(rig, "momentum")))
        rig.run(90)
        self.assertEqual(statuses, [(12, "no state for today\n"), (0, "active\n")])
        self.assertEqual(self.status(rig, "momentum"), (13, "stopped\n"))
        rig = Rig(self, "reverter")
        rig.at(65, lambda: setattr(rig.fx, "usdt", rig.fx.usdt - 26_000_000))
        rig.at(180, lambda: statuses.append(self.status(rig, "reverter")))
        rig.run(200)
        code, text = statuses[-1]
        self.assertEqual(code, 11)
        self.assertRegex(text, r"^stopped since 2027-\d\d-\d\d \d\d:\d\d:\d\d UTC")


def house_text(name, text):
    for old, new in (("fbx-ccxt-source", f"fbx-{name}-source"), ("%h/fbx-ccxt", f"%h/fbx-{name}"), ("fbx-maker", f"fbx-{name}"),
                     ("fbx_ccxt.maker", f"fbx_ccxt.house {name}"), ("maker.toml", f"{name}.toml")):
        text = text.replace(old, new)
    return [line for line in text.splitlines() if not line.startswith("Description=") and not line.startswith("Environment=FBX_SERVICE=")]


class RunFiles(unittest.TestCase):
    def test_each_unit_is_the_makers_with_its_own_names(self):
        for name in ("momentum", "reverter"):
            for suffix in (".service", "-update.service", "-update.timer"):
                maker = read(os.path.join(DEPLOY, f"fbx-maker{suffix}"))
                house = read(os.path.join(DEPLOY, f"fbx-{name}{suffix}"))
                self.assertEqual(house_text(name, maker), [line for line in house.splitlines() if not line.startswith("Description=") and not line.startswith("Environment=FBX_SERVICE=")], f"{name}{suffix}")

    def test_each_updater_unit_restarts_its_own_service(self):
        for name in ("momentum", "reverter"):
            self.assertIn(f"Environment=FBX_SERVICE=fbx-{name}.service", read(os.path.join(DEPLOY, f"fbx-{name}-update.service")))

    def test_the_runbook_covers_both_agents(self):
        text = read(os.path.join(DEPLOY, "README.md"))
        self.assertRegex(text, r"(?m)^## House agents: Momentum and Mean reverter")
        self.assertRegex(text, r"(?m)^## Install an agent \(momentum or reverter\)")
        self.assertRegex(text, r"(?m)^## Label it as the operator's")
        for line in ("~/.config/fbx-<name>/<name>.toml", "fbx_ccxt.house <name>", "deploy/<name>.example.toml", "FBX_SERVICE=fbx-<name>.service",
                     "systemctl --user enable --now fbx-<name>.service fbx-<name>-update.timer", "leaderboard_profile SET operator = true"):
            self.assertIn(line, text)

    def test_the_spec_exists_and_states_the_volume_arithmetic(self):
        text = read(os.path.join(ROOT, "specs", "003-house-agents-v0.md"))
        self.assertRegex(text, r"16 orders x 3 lots = 48 lots")
        self.assertIn("leaderboard_profile", text)
        self.assertTrue(re.search(r"20 \+ 10 = 30 bp is under 35 bp", text))


if __name__ == "__main__":
    unittest.main()
