import math
from collections import deque

from .quotes import BP, FEE_MICROS, SATS_PER_LOT, Quote, ask_at, bid_at

HOUR_MS = 3_600_000
SAMPLE_MS = 5_000
WINDOW_MS = 30 * 60_000
MIN_HISTORY_MS = 60_000
VARIANCE_FLOOR = (50 / BP) ** 2
NEAR_BP = 3
SIDES = ("buy", "sell")


class InventoryQuotes:
    def __init__(self, cfg):
        self.cfg = cfg
        self.samples = deque()
        self.hour = None
        self.fills = []

    def restore(self, hour, fills):
        if hour is not None:
            fields = ("limit", "spent", "extra", "last_price")
            if not isinstance(hour, dict) or type(hour.get("number")) is not int or any(
                not isinstance(hour.get(side), dict)
                or any(type(hour[side].get(key)) is not int or hour[side][key] < 0 for key in fields)
                for side in SIDES
            ):
                raise ValueError("invalid hourly inventory state")
        if not isinstance(fills, list) or any(
            not isinstance(fill, list) or len(fill) != 3 or fill[0] not in SIDES
            or any(type(value) is not int or value <= 0 for value in fill[1:])
            for fill in fills
        ):
            raise ValueError("invalid pending inventory fills")
        self.hour = hour
        self.fills = fills

    def fill(self, side, price, lots):
        self.fills.append((side, price, lots))

    def variance(self, at_ms, mid):
        while self.samples and at_ms - self.samples[0][0] > WINDOW_MS:
            self.samples.popleft()
        if not self.samples or at_ms - self.samples[-1][0] >= SAMPLE_MS:
            self.samples.append((at_ms, mid))
        elapsed = self.samples[-1][0] - self.samples[0][0]
        if elapsed < MIN_HISTORY_MS:
            return VARIANCE_FLOOR
        previous = self.samples[0][1]
        squared = 0
        for _, price in self.samples:
            squared += math.log(price / previous) ** 2
            previous = price
        return max(VARIANCE_FLOOR, squared * HOUR_MS / elapsed)

    def update_hour(self, now, btc, usdt, mid):
        number = now // HOUR_MS
        changed = self.hour is None or self.hour["number"] != number or bool(self.fills)
        if self.hour is None or self.hour["number"] != number:
            holdings = {"buy": usdt // (mid + FEE_MICROS), "sell": btc // SATS_PER_LOT}
            self.hour = {"number": number, **{
                side: {"limit": max(1, lots * self.cfg.hourly_balance_bp // BP),
                       "spent": 0, "extra": 0, "last_price": 0}
                for side, lots in holdings.items()
            }}
        for side, price, lots in self.fills:
            budget = self.hour[side]
            if budget["spent"] >= budget["limit"]:
                budget["extra"] += 1
            budget["spent"] += lots
            budget["last_price"] = price
        self.fills.clear()
        return changed

    def targets(self, variance, mid, band, btc, usdt, minimum):
        gamma = self.cfg.risk_gamma
        risk = gamma * variance
        btc_value = btc * mid / SATS_PER_LOT
        total = btc_value + usdt
        position = 2 * btc_value / total - 1 if total else 0
        reservation = mid * (1 - position * risk)
        half = mid * max(self.cfg.spread_floor_bp / BP, risk / 2 + math.log1p(gamma / self.cfg.risk_kappa) / gamma)
        buy_max, sell_min = band
        buy = min(math.floor(reservation - half), bid_at(mid, NEAR_BP), mid - 1, buy_max)
        sell = max(math.ceil(reservation + half), ask_at(mid, NEAR_BP), mid + 1, sell_min)
        buy_edge = max(1, min(sell_min, buy_max, mid - 1))
        sell_edge = max(buy_max, sell_min, mid + 1)
        quotes = {}
        for side, price, edge, tilt in (("buy", buy, buy_edge, -position), ("sell", sell, sell_edge, position)):
            budget = self.hour[side]
            left = budget["limit"] - budget["spent"]
            direction = -1 if side == "buy" else 1
            if left <= 0 or minimum:
                step = max(1, math.ceil(mid * self.cfg.fill_step_bp / BP))
                price += direction * step * (budget["extra"] + 1)
                if left <= 0 and budget["last_price"]:
                    bound = budget["last_price"] + direction * step
                    price = min(price, bound) if side == "buy" else max(price, bound)
            if side == "buy":
                price = min(usdt - FEE_MICROS, max(edge, price))
                if price < edge:
                    continue
                held = usdt // (price + FEE_MICROS)
            else:
                price = min(edge, price)
                held = btc // SATS_PER_LOT
            if held:
                tilt_lots = max(1, min(6, round(4 + (4 if tilt > 0 else 6) * tilt)))
                capped = max(1, (self.cfg.max_notional_usdt * 1_000_000 - sell_edge - buy_max) // (2 * price))
                lots = 1 if minimum else max(1, min(tilt_lots, held // 100, left, capped))
                quotes[side] = Quote(side, price, lots)
        return reservation, quotes
