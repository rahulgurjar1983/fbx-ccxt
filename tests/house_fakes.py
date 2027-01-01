import io
import json
import os
import re
import tempfile

from fakes import MID, FakeClock, FakeExchange
from test_client import key_file

from fbx_ccxt.client import Client, RateBudget
from fbx_ccxt.house.base import DryClient
from fbx_ccxt.house.momentum import Momentum
from fbx_ccxt.house.momentum import validate as momentum_validate
from fbx_ccxt.house.momentum import Config as MomentumConfig
from fbx_ccxt.house.reverter import Config as ReverterConfig
from fbx_ccxt.house.reverter import Reverter
from fbx_ccxt.house.reverter import validate as reverter_validate
from fbx_ccxt.keyfile import read_key
from fbx_ccxt.maker.bot import JsonLog


class HouseExchange(FakeExchange):
    def __init__(self, clock, **kw):
        super().__init__(clock, **kw)
        self.outside = MID
        self.outside_age_ms = 1_000
        self.outside_reason = None
        self.with_outside = True
        self.leaderboard_name = "trader-test"
        self.leaderboard_hidden = False
        self.agent_profile = None

    def route(self, method, target, path, body, parsed, headers):
        if path not in ("/v1/leaderboard/me", "/v1/account/agent"):
            return super().route(method, target, path, body, parsed, headers)
        problem = self.check_signature(method, target, body, headers)
        if problem:
            return problem
        profile = {"name": self.leaderboard_name, "hidden": self.leaderboard_hidden, "name_changeable_at": None}
        if method == "GET" and path == "/v1/leaderboard/me" and not body:
            return self.answer(200, {
                **profile, "period": "all", "sort": "return", "rank": None, "ranked": False,
                "reason": "operator", "pnl": "0", "not_counted": "0", "return_percent": "0", "fills": 0, "warming": False,
            })
        if method != "POST":
            return self.refuse(404, "not_found")
        if headers.get("Content-Type") != "application/json" or not isinstance(parsed, dict):
            return self.refuse(400, "bad_request")
        name = parsed.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9-]{3,20}", name):
            return self.refuse(400, "name_unfit")
        if path == "/v1/account/agent":
            model = parsed.get("model")
            if set(parsed) != {"name", "model"} or not isinstance(model, str) or not 1 <= len(model) <= 100:
                return self.refuse(400, "bad_request")
            self.agent_profile = {**parsed, "source": None, "share_detail": False}
            return self.answer(200, {"agent": self.agent_profile})
        if set(parsed) != {"name"} or name.lower().startswith("trader-"):
            return self.refuse(400, "name_unfit")
        self.leaderboard_name = name
        return self.answer(200, {**profile, "name": name})

    def markets(self):
        status, headers, raw = super().markets()
        body = json.loads(raw)
        if self.with_outside:
            body["outside"] = {"age_ms": self.outside_age_ms, "price": f"{self.outside // 100}.{self.outside % 100:02d}", "time": "2027-01-01T06:38:40.906029Z"}
        body["outside_reason"] = self.outside_reason
        return status, headers, json.dumps(body).encode()


KINDS = {"momentum": (MomentumConfig, momentum_validate, Momentum), "reverter": (ReverterConfig, reverter_validate, Reverter)}


class Rig:
    def __init__(self, test, kind, dry=False, seed=1, **changes):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        d = self.dir.name
        self.clock = FakeClock()
        self.fx = HouseExchange(self.clock)
        config, validate, agent = KINDS[kind]
        settings = {"base_url": "http://127.0.0.1:8080", "environment": "local", "key_file": key_file(d), "seed": seed,
                    "state_file": os.path.join(d, "state.json"), "stop_file": os.path.join(d, "STOP"), **changes}
        self.cfg = validate(config(**settings))
        self.client = Client(self.cfg.base_url, read_key(self.cfg.key_file), self.fx, self.clock, RateBudget(self.cfg.rate_per_second, self.cfg.rate_burst, self.clock))
        self.out = io.StringIO()
        self.events = []
        self.end_ms = None
        self.final = None
        self.clock.hooks.append(self.fire)
        self.agent = agent(self.cfg, DryClient(self.client) if dry else self.client, self.clock, JsonLog(self.out, self.clock), self.stop_requested)

    def at(self, seconds, action):
        self.events.append([self.clock.now_ms() + int(seconds * 1000), action])

    def fire(self):
        for e in [e for e in self.events if e[0] <= self.clock.now_ms()]:
            self.events.remove(e)
            e[1]()

    def stop_requested(self):
        stop = self.end_ms is not None and self.clock.now_ms() >= self.end_ms
        if stop and self.final is None:
            self.final = dict(self.fx.orders)
        return stop

    def run(self, seconds):
        self.end_ms = self.clock.now_ms() + int(seconds * 1000)
        return self.agent.run()

    def logs(self, event=None):
        lines = [json.loads(line) for line in self.out.getvalue().splitlines()]
        return [line for line in lines if event is None or line["event"] == event]

    def places(self):
        return [r["body"] for r in self.fx.paths("POST", "/v1/orders")]

    def cancel_alls(self):
        return self.fx.paths("DELETE", "/v1/orders")

    def trade(self, lots):
        self.fx.btc += lots * 10_000
        self.fx.usdt -= lots * MID
