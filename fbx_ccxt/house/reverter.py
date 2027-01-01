from dataclasses import dataclass

from ..maker.quotes import apart, ask_at, bid_at, crosses
from .base import Agent, Common, ConfigError, check, load as load_file


@dataclass(frozen=True)
class Config(Common):
    max_position_lots: int = 6
    quote_bp: int = 50
    min_quote_bp: int = 35
    skew_bp_per_lot: int = 4
    requote_bp: int = 10
    lots: int = 2
    day_lots_limit: int = 24
    public_name: str = "house-reverter"


def validate(c):
    return check(c, [
        (1 <= c.lots <= 3, "lots must be 1 to 3"),
        (35 <= c.min_quote_bp < c.quote_bp <= 500, "min_quote_bp must be at least 35 and under quote_bp, which is at most 500: the quotes stay outside the market maker's and out of the momentum agent's reach"),
        (1 <= c.requote_bp <= 10, "requote_bp must be 1 to 10"),
        (c.skew_bp_per_lot <= 20, "skew_bp_per_lot must be at most 20"),
        (c.lots <= c.day_lots_limit <= 100, "day_lots_limit must be from lots to 100"),
    ])


def load(path):
    return load_file(path, Config, validate)


class Reverter(Agent):
    name = "reverter"

    def no_reference(self):
        self.pull()

    def wanted(self, c):
        cfg, m, pos = self.cfg, c.market, c.position
        near = max(cfg.min_quote_bp, cfg.quote_bp - cfg.skew_bp_per_lot * abs(pos))
        bid_off, ask_off = (near, cfg.quote_bp) if pos < 0 else (cfg.quote_bp, near)
        bid = min(bid_at(m.reference, bid_off), m.buy_max)
        ask = max(ask_at(m.reference, ask_off), m.sell_min)
        want = {}
        if 1 <= bid < m.reference and pos + cfg.lots <= cfg.max_position_lots and self.can_pay(c.balance, "buy", bid, cfg.lots):
            want["buy"] = bid
        if ask > m.reference and pos - cfg.lots >= -cfg.max_position_lots and self.can_pay(c.balance, "sell", ask, cfg.lots):
            want["sell"] = ask
        return want

    def act(self, c):
        cfg = self.cfg
        if c.traded >= cfg.day_lots_limit:
            self.log("skip", why="day_cap", traded=c.traded)
            self.pull()
            return
        want = self.wanted(c)
        own = self.client.open_orders()
        cancelled = False
        for o in own:
            price = want.get(o.side)
            if not o.queued and (price is None or o.lots != cfg.lots or apart(o.price, price, cfg.requote_bp)):
                self.client.cancel(o.id)
                cancelled = True
        if cancelled:
            own = self.client.open_orders()
        for side, price in want.items():
            if any(o.side == side for o in own) or crosses(side, price, [(o.side, o.price) for o in own]):
                continue
            self.place(side, price, cfg.lots, "gtc")
