import dataclasses
import json
import os
import random
from dataclasses import dataclass
from datetime import datetime, timezone

from ..client import Balance, Refusal, TimestampError, TransportError, check_base
from ..maker.bot import EXIT_CLOCK_SKEW, EXIT_FAULT, EXIT_STOPPED, start_with_timestamp_retry, tolerate_timestamp
from ..maker.config import ENVIRONMENTS, ConfigError, read_toml
from ..maker.quotes import BP, FEE_MICROS, SATS_PER_LOT, decimal_ticks, equity_micro
from ..maker.status import activity
from ..maker.sweep import sweep

MINUTE_MS = 60_000
SWEEP_MS = 30_000


@dataclass(frozen=True)
class Common:
    base_url: str
    environment: str
    key_file: str
    state_file: str
    stop_file: str
    seed: int
    loss_limit_usdt: int = 25
    max_position_lots: int = 10
    max_errors: int = 5
    min_offset_s: int = 3
    max_offset_s: int = 57
    request_timeout_ms: int = 5_000
    rate_per_second: int = 2
    rate_burst: int = 2
    faucet: bool = True
    faucet_below_usdt: int = 500


@dataclass(frozen=True)
class Market:
    reference: int | None
    buy_max: int | None
    sell_min: int | None
    outside: int | None
    outside_age_ms: int | None
    outside_reason: str | None


@dataclass(frozen=True)
class Ctx:
    now: int
    market: Market
    balance: Balance
    position: int
    pnl_micros: int
    traded: int


class Stop(Exception):
    def __init__(self, code, why, **fields):
        super().__init__(why)
        self.code = code
        self.why = why
        self.fields = fields


def type_problems(c):
    problems = []
    for f in dataclasses.fields(c):
        value = getattr(c, f.name)
        if f.type is int and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            problems.append(f"{f.name} must be a whole number, not {value!r}")
        if f.type is bool and not isinstance(value, bool):
            problems.append(f"{f.name} must be true or false, not {value!r}")
        if f.type is str and not isinstance(value, str):
            problems.append(f"{f.name} must be text, not {value!r}")
    return problems


def common_rules(c):
    return [
        (c.environment in ENVIRONMENTS, f"environment must be one of {ENVIRONMENTS}: the agent never runs in production"),
        (bool(c.key_file and c.state_file and c.stop_file), "key_file, state_file and stop_file must be set"),
        (1 <= c.loss_limit_usdt <= 100, "loss_limit_usdt must be 1 to 100"),
        (1 <= c.max_position_lots <= 50, "max_position_lots must be 1 to 50"),
        (1 <= c.max_errors <= 10, "max_errors must be 1 to 10"),
        (1 <= c.min_offset_s < c.max_offset_s <= 58, "min_offset_s must be at least 1 and under max_offset_s, which is at most 58"),
        (1 <= c.rate_per_second <= 5 and 1 <= c.rate_burst <= 5, "rate_per_second and rate_burst must be 1 to 5"),
    ]


def check(c, rules):
    problems = type_problems(c)
    if problems:
        raise ConfigError("; ".join(problems))
    problems = [message for good, message in common_rules(c) + rules if not good]
    try:
        check_base(c.base_url)
    except ValueError as e:
        problems.append(str(e))
    if problems:
        raise ConfigError("; ".join(problems))
    return c


def load(path, config, validate):
    values = read_toml(path)
    unknown = sorted(set(values) - {f.name for f in dataclasses.fields(config)})
    if unknown:
        raise ConfigError(f"unknown settings: {unknown}")
    try:
        return validate(config(**values))
    except TypeError as e:
        raise ConfigError(str(e)) from e


def due_ms(seed, minute, min_offset_s, max_offset_s):
    offset = random.Random(f"{seed}:{minute}").randrange(min_offset_s * 1000, max_offset_s * 1000 + 1)
    return minute * MINUTE_MS + offset


def utc_day(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()


def parse_market(answer):
    def ticks(value):
        try:
            return decimal_ticks(value["price"] if isinstance(value, dict) else value)
        except (ValueError, KeyError, TypeError):
            return None
    accepted = answer.get("accepted") if isinstance(answer.get("accepted"), dict) else {}
    outside = answer.get("outside") if isinstance(answer.get("outside"), dict) else {}
    age = outside.get("age_ms")
    return Market(ticks(answer.get("reference")), ticks(accepted.get("buy_max")), ticks(accepted.get("sell_min")), ticks(outside),
                  age if isinstance(age, int) else None, answer.get("outside_reason"))


class DryClient:
    def __init__(self, client):
        self.client = client

    def markets(self):
        return self.client.markets()

    def balance(self):
        return Balance(10_000_000_000, 0, 10_000_000, 0, 0)

    def open_orders(self):
        return []

    def cancel_all(self):
        return None

    def cancel(self, order_id):
        return None

    def faucet(self):
        return None


class Agent:
    name = "agent"

    def __init__(self, cfg, client, clock, log, stop_requested, beat=lambda: None, ready=lambda: None):
        self.cfg = cfg
        self.client = client
        self.clock = clock
        self.log = log
        self.stop_requested = stop_requested
        self.beat = beat
        self.ready = ready
        self.dry = isinstance(client, DryClient)
        self.state = None
        self.errors = 0
        self.last_id = 0

    def stopping(self):
        return self.stop_requested() or os.path.exists(self.cfg.stop_file)

    def run(self):
        if self.stopping():
            self.log("stopped", exit=EXIT_STOPPED, reason="stop requested before start; nothing placed")
            return EXIT_STOPPED
        try:
            with activity(self.cfg.state_file, self.clock, every_ms=0) as publish:
                return self.run_active(publish)
        except OSError as e:
            self.log("stopped", exit=EXIT_FAULT, reason="could not hold the status lock", error=str(e))
            return EXIT_FAULT

    def run_active(self, publish):
        try:
            start_with_timestamp_retry(self)
            if self.stopping():
                raise Stop(EXIT_STOPPED, "stop requested")
            self.ready()
            next_ms = self.schedule()
            while True:
                if self.stopping():
                    raise Stop(EXIT_STOPPED, "stop requested")
                now = self.clock.now_ms()
                if now >= next_ms:
                    with tolerate_timestamp(self.log):
                        if self.guarded():
                            publish()
                    next_ms = self.schedule()
                self.beat()
                self.clock.sleep(max(0.02, min(1.0, (next_ms - self.clock.now_ms()) / 1000)))
        except Stop as s:
            return self.shutdown(s)
        except TimestampError as e:
            return self.shutdown(Stop(EXIT_CLOCK_SKEW, e.message))
        except Exception as e:
            return self.shutdown(Stop(EXIT_FAULT, "unexpected error", error=f"{type(e).__name__}: {e}"))

    def schedule(self):
        now = self.clock.now_ms()
        due = due_ms(self.cfg.seed, now // MINUTE_MS, self.cfg.min_offset_s, self.cfg.max_offset_s)
        return due if due > now else due_ms(self.cfg.seed, now // MINUTE_MS + 1, self.cfg.min_offset_s, self.cfg.max_offset_s)

    def start(self):
        self.state = self.read_state()
        self.client.markets()
        self.log("started", agent=self.name, seed=self.cfg.seed, dry_run=self.dry)
        if not self.dry:
            if sweep(self.client, self.clock, self.log, SWEEP_MS, starting=True) != 0:
                raise Stop(EXIT_FAULT, "leftover orders did not go")
            with tolerate_timestamp(self.log):
                self.set_public_names()

    def set_public_names(self):
        name = self.cfg.public_name
        leaderboard = "/v1/leaderboard/me"
        try:
            current = self.client.call("GET", leaderboard)
            if not isinstance(current, dict) or not isinstance(current.get("name"), str):
                raise Refusal(200, "answer", "leaderboard has no name")
            if current["name"] != name:
                self.client.call("POST", leaderboard, {"name": name})
        except TimestampError:
            raise
        except (Refusal, TransportError) as e:
            self.log("public_name_failed", path=leaderboard, why=str(e))

        alias = "/v1/account/agent"
        try:
            self.client.call("POST", alias, {"name": name, "model": "rule-based, operator's house agent"})
        except TimestampError:
            raise
        except (Refusal, TransportError) as e:
            self.log("public_name_failed", path=alias, why=str(e))

    def shutdown(self, stop):
        self.log("stopping", reason=stop.why, exit=stop.code, **stop.fields)
        swept = 0 if self.dry else sweep(self.client, self.clock, self.log, SWEEP_MS)
        code = stop.code if swept == 0 else EXIT_FAULT
        if EXIT_CLOCK_SKEW in (stop.code, swept):
            code = EXIT_CLOCK_SKEW
        self.log("stopped", exit=code)
        return code

    def guarded(self):
        try:
            self.tick()
            self.errors = 0
            return True
        except TimestampError:
            raise
        except (Refusal, TransportError) as e:
            self.errors += 1
            self.log("error", why=str(e), count=self.errors)
            if isinstance(e, Refusal) and e.code == "generation":
                self.client.generation = None
            if self.errors >= self.cfg.max_errors:
                raise Stop(EXIT_FAULT, "repeated errors", count=self.errors)
            if isinstance(e, Refusal) and e.status == 429:
                self.clock.sleep(min(30, e.retry_after or 2 ** self.errors))

    def read_state(self):
        try:
            with open(self.cfg.state_file, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            return None
        return state if isinstance(state, dict) else None

    def save_state(self):
        temporary = f"{self.cfg.state_file}.tmp"
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(self.state, f, sort_keys=True)
        os.replace(temporary, self.cfg.state_file)

    def totals(self):
        b = self.client.balance()
        return b, b.usdt_available + b.usdt_reserved, b.btc_available + b.btc_reserved

    def claim_faucet(self, balance, reference):
        if not self.cfg.faucet or balance.usdt_available >= self.cfg.faucet_below_usdt * 1_000_000:
            return balance
        before = (balance.usdt_available + balance.usdt_reserved, balance.btc_available + balance.btc_reserved)
        try:
            self.client.faucet()
        except Refusal as e:
            if e.code != "faucet_used":
                raise
            return balance
        balance, usdt, btc = self.totals()
        if self.state:
            self.state["target_btc"] += btc - before[1]
            self.state["start_micros"] += (usdt - before[0]) + (btc - before[1]) * reference // BP
        self.log("faucet", usdt_micros=usdt, btc_sats=btc)
        return balance

    def tick(self):
        now = self.clock.now_ms()
        self.log("tick")
        market = parse_market(self.client.markets())
        day = utc_day(now)
        if self.state and self.state.get("day") == day and self.state.get("stopped_since_ms"):
            return
        if market.reference is None or market.buy_max is None or market.sell_min is None:
            self.log("skip", why="no_reference")
            self.no_reference()
            return
        balance = self.claim_faucet(self.client.balance(), market.reference)
        usdt, btc = balance.usdt_available + balance.usdt_reserved, balance.btc_available + balance.btc_reserved
        equity = equity_micro(usdt, btc, market.reference)
        if not self.state or self.state.get("day") != day:
            target = self.state["target_btc"] if self.state else btc
            self.state = {"day": day, "start_micros": equity, "target_btc": target, "traded": 0, "last_position": 0, "orders": 0, "last_order_ms": 0, "stopped_since_ms": 0}
        sign = 1 if btc >= self.state["target_btc"] else -1
        position = sign * (abs(btc - self.state["target_btc"]) // SATS_PER_LOT)
        self.state["traded"] += abs(position - self.state["last_position"])
        self.state["last_position"] = position
        pnl = equity - self.state["start_micros"]
        if pnl < -self.cfg.loss_limit_usdt * 1_000_000:
            self.state["stopped_since_ms"] = now
            self.save_state()
            self.pull()
            self.log("loss_stop", pnl_micros=pnl, limit_usdt=self.cfg.loss_limit_usdt)
            return
        self.save_state()
        self.act(Ctx(now, market, balance, position, pnl, self.state["traded"]))

    def pull(self):
        if self.client.open_orders():
            self.client.cancel_all()
            self.log("pulled")

    def no_reference(self):
        return None

    def next_id(self):
        self.last_id = max(self.last_id + 1, self.clock.now_us())
        return self.last_id

    def place(self, side, price, lots, tif):
        if self.dry:
            self.log("would_place", side=side, price=price, lots=lots, tif=tif)
        else:
            self.client.place(self.next_id(), side, price, lots, tif)
            self.log("placed", side=side, price=price, lots=lots, tif=tif)
        self.state["orders"] += 1
        self.state["last_order_ms"] = self.clock.now_ms()
        self.save_state()

    def can_pay(self, balance, side, price, lots):
        if side == "buy":
            return balance.usdt_available >= price * lots + FEE_MICROS
        return balance.btc_available >= lots * SATS_PER_LOT
