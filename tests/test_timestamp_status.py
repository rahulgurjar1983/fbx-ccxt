import contextlib
from email.utils import formatdate
import io
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from fakes import MID, FakeClock
from house_fakes import Rig as HouseRig
from test_maker_bot import Rig as MakerRig

from fbx_ccxt.house.__main__ import main as house_status
from fbx_ccxt.maker.__main__ import main as maker_status


KINDS = ("maker", "momentum", "reverter")
DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
ORDER = "/v1/orders"


def make_rig(test, kind):
    if kind == "maker":
        return MakerRig(test), 5
    rig = HouseRig(test, kind)
    if kind == "momentum":
        rig.at(600, lambda: setattr(rig.fx, "outside", MID + 25_000))
    return rig, 680 if kind == "momentum" else 90


class LateExchange:
    def __init__(self, rig, refusals, skew_s):
        self.fx = rig.fx
        self.clock = rig.clock
        self.refusals = refusals
        self.skew_s = skew_s
        self.rejected = []
        self.probes = []
        self.orders_on_retry = None
        rig.client.transport = self

    def send(self, method, url, body, headers):
        if method == "POST" and url.endswith(ORDER) and len(self.rejected) < self.refusals:
            self.fx.force(method, ORDER, 401, {"code": "timestamp", "message": "refused: timestamp"})
        status, answer_headers, data = self.fx.send(method, url, body, headers)
        request = self.fx.requests[-1]
        if method == "POST" and request["path"] == ORDER and status == 401:
            self.rejected.append(request)
        if method == "POST" and request["path"] == ORDER and status == 200 and self.rejected:
            if request["body"]["client_id"] == self.rejected[0]["body"]["client_id"]:
                self.orders_on_retry = list(self.fx.orders.values())
        if method == "GET" and request["path"] == "/v1/markets" and len(self.rejected) == self.refusals:
            self.probes.append(request)
            if self.skew_s is not None:
                answer_headers = {**answer_headers, "dAtE": formatdate(self.clock.now_ms() // 1000 + self.skew_s, usegmt=True)}
        return status, answer_headers, data


class Timestamp(unittest.TestCase):
    def test_one_late_order_is_retried_with_fresh_signing_and_placed_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                rig, duration = make_rig(self, kind)
                exchange = LateExchange(rig, 1, None)
                rig.client.budget.burst = 1
                rig.client.budget.tokens = 1
                self.assertEqual(rig.run(duration), 0)
                rejected, = exchange.rejected
                order_requests = rig.fx.paths("POST", ORDER)
                retry = order_requests[order_requests.index(rejected) + 1]
                self.assertEqual(rejected["body"], retry["body"])
                for header in ("fbx-timestamp", "fbx-nonce", "fbx-signature"):
                    self.assertNotEqual(rejected["headers"][header], retry["headers"][header], header)
                self.assertGreaterEqual(retry["at"] - rejected["at"], 100, "the retry takes a fresh rate-budget token")
                placed, = exchange.orders_on_retry
                self.assertEqual(placed.client_id, retry["body"]["client_id"])
                self.assertEqual([p for p in exchange.probes if rejected["at"] <= p["at"] < retry["at"]], [])

    def test_three_refusals_probe_public_date_then_stop_on_skew(self):
        for kind, skew in zip(KINDS, (9, -9, 9)):
            with self.subTest(kind=kind):
                rig, duration = make_rig(self, kind)
                exchange = LateExchange(rig, 3, skew)
                self.assertEqual(rig.run(duration), 5)
                self.assertEqual(len(rig.fx.paths("POST", ORDER)), 3)
                self.assertEqual(len({r["body"]["client_id"] for r in exchange.rejected}), 1)
                self.assertEqual(len({r["headers"]["fbx-nonce"] for r in exchange.rejected}), 3)
                probe, = exchange.probes
                self.assertNotIn("fbx-signature", probe["headers"])
                self.assertEqual(rig.fx.requests.index(probe), rig.fx.requests.index(exchange.rejected[-1]) + 1)
                self.assertEqual(rig.fx.client_ids, {})
                logs = rig.logs()
                stop, = (line for line in logs if line["event"] == "stopping")
                self.assertEqual(stop["reason"], f"clock skew of {skew} s")
                self.assertTrue(any(line.get("skew_s") == skew for line in logs))

    def test_three_refusals_within_the_window_or_without_date_leave_the_bot_running(self):
        for skew in (5, None):
            with self.subTest(skew=skew):
                rig = MakerRig(self)
                exchange = LateExchange(rig, 3, skew)
                self.assertEqual(rig.run(12), 0)
                self.assertEqual(len(exchange.rejected), 3)
                self.assertTrue(exchange.probes)
                self.assertTrue(rig.fx.client_ids)


class Status(unittest.TestCase):
    def read_cli(self, rig, kind, *, now_ms=None):
        cfg = rig.cfg
        clock = rig.clock if now_ms is None else FakeClock(now_ms)
        settings = {k: getattr(cfg, k) for k in ("base_url", "environment", "key_file", "state_file", "stop_file")}
        if kind != "maker":
            settings["seed"] = cfg.seed
        path = Path(cfg.state_file).with_name("status-test.toml")
        path.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in settings.items()), encoding="utf-8")
        argv = ["--config", str(path), "--status"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            if kind == "maker":
                with patch("fbx_ccxt.maker.__main__.SystemClock", return_value=clock):
                    code = maker_status(argv)
            else:
                code = house_status([kind, *argv], clock)
        return code, out.getvalue().strip()

    def test_recent_day_state_after_process_exit_is_stopped(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                rig, _ = make_rig(self, kind)
                self.assertEqual(rig.run(90), 0)
                self.assertTrue(Path(rig.cfg.state_file).is_file())
                self.assertEqual(self.read_cli(rig, kind), (13, "stopped"))

    def test_live_process_with_an_old_state_line_is_stale(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                rig, _ = make_rig(self, kind)
                results = []

                def read_while_running():
                    results.append(self.read_cli(rig, kind))
                    results.append(self.read_cli(rig, kind, now_ms=rig.clock.now_ms() + 121_000))

                rig.at(90, read_while_running)
                self.assertEqual(rig.run(95), 0)
                self.assertEqual(results[0], (0, "quoting normally" if kind == "maker" else "active"))
                code, message = results[1]
                self.assertEqual(code, 13)
                self.assertTrue(re.fullmatch(r"stale since \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", message), message)


class Restart(unittest.TestCase):
    def test_all_three_units_back_off_with_a_one_minute_cap(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                unit = (DEPLOY / f"fbx-{kind}.service").read_text(encoding="utf-8")
                settings = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
                self.assertEqual(settings["Restart"], "on-failure")
                self.assertEqual(int(settings["RestartSec"]), 15)
                self.assertEqual(int(settings["RestartSteps"]), 5)
                self.assertEqual(int(settings["RestartMaxDelaySec"]), 60)
                self.assertEqual(int(settings["StartLimitIntervalSec"]), 86_400)
                self.assertEqual(int(settings["StartLimitBurst"]), 30)
