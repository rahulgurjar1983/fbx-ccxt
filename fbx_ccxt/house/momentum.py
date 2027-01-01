from collections import deque
from dataclasses import dataclass

from ..maker.quotes import BP, ask_at, bid_at
from .base import Agent, Common, ConfigError, check, load as load_file

LOOKBACK_SLACK_MS = 90_000


@dataclass(frozen=True)
class Config(Common):
    lookback_min: int = 10
    threshold_bp: int = 30
    through_bp: int = 20
    max_lots: int = 3
    cooldown_min: int = 5
    max_orders_day: int = 16
    outside_max_age_ms: int = 30_000
    public_name: str = "house-momentum"


def validate(c):
    return check(c, [
        (1 <= c.lookback_min <= 60, "lookback_min must be 1 to 60"),
        (5 <= c.threshold_bp <= 500, "threshold_bp must be 5 to 500"),
        (1 <= c.through_bp <= 20, "through_bp must be 1 to 20: the order must not reach the mean reverter's quotes"),
        (1 <= c.max_lots <= 3, "max_lots must be 1 to 3"),
        (1 <= c.cooldown_min <= 60, "cooldown_min must be 1 to 60"),
        (1 <= c.max_orders_day <= 48, "max_orders_day must be 1 to 48"),
        (1_000 <= c.outside_max_age_ms <= 60_000, "outside_max_age_ms must be 1000 to 60000"),
    ])


def load(path):
    return load_file(path, Config, validate)


def size_lots(move, past, threshold_bp, max_lots):
    return max(1, min(max_lots, abs(move) * BP // (threshold_bp * past)))


def moved(move, past, threshold_bp):
    return abs(move) * BP > threshold_bp * past


class Momentum(Agent):
    name = "momentum"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.samples = deque()

    def outside_problem(self, market):
        if market.outside is None:
            return "no_outside"
        if market.outside_reason:
            return "outside_unavailable"
        if market.outside_age_ms is None or market.outside_age_ms > self.cfg.outside_max_age_ms:
            return "outside_stale"
        return None

    def past_price(self, now):
        target = now - self.cfg.lookback_min * 60_000
        at, price = min(self.samples, key=lambda s: abs(s[0] - target))
        return price if abs(at - target) <= LOOKBACK_SLACK_MS else None

    def act(self, c):
        problem = self.outside_problem(c.market)
        if problem:
            self.log("skip", why=problem)
            return
        cfg, price = self.cfg, c.market.outside
        self.samples.append((c.now, price))
        while self.samples[0][0] < c.now - cfg.lookback_min * 60_000 - LOOKBACK_SLACK_MS:
            self.samples.popleft()
        past = self.past_price(c.now)
        if past is None:
            self.log("skip", why="warming_up")
            return
        move = price - past
        if not moved(move, past, cfg.threshold_bp):
            self.log("hold", move_ticks=move, past=past, now=price)
            return
        lots = size_lots(move, past, cfg.threshold_bp, cfg.max_lots)
        side = "buy" if move > 0 else "sell"
        held = c.position + lots if side == "buy" else c.position - lots
        limit = min(ask_at(c.market.reference, cfg.through_bp), c.market.buy_max) if side == "buy" else max(bid_at(c.market.reference, cfg.through_bp), c.market.sell_min)
        why = (
            "order_cap" if self.state["orders"] >= cfg.max_orders_day
            else "cooldown" if c.now - self.state["last_order_ms"] < cfg.cooldown_min * 60_000
            else "position_bound" if abs(held) > cfg.max_position_lots
            else "funds" if not self.can_pay(c.balance, side, limit, lots)
            else None
        )
        if why:
            self.log("skip", why=why, side=side, lots=lots)
            return
        self.place(side, limit, lots, "ioc")
