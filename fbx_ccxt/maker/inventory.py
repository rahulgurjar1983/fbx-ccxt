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

    def defensive_targets(self, variance, mid, band, btc, usdt, held_sats):
        cfg = self.cfg
        risk = cfg.risk_gamma * variance
        normal = max(cfg.spread_floor_bp / BP, risk / 2 + math.log1p(cfg.risk_gamma / cfg.risk_kappa) / cfg.risk_gamma)
        half = mid * normal * cfg.defensive_spread_multiple
        bound = cfg.inventory_limit_lots * SATS_PER_LOT
        buy_max, sell_min = band
        buy_edge = max(1, min(sell_min, buy_max, mid - 1))
        sell_edge = max(buy_max, sell_min, mid + 1)
        quotes = {}
        for side in SIDES:
            adding = held_sats if side == "buy" else -held_sats
            if adding >= bound:
                far = self.far_quote(side, mid, normal, band, btc, usdt, adding - bound, buy_edge, sell_edge)
                if far is not None:
                    quotes[side] = far
                continue
            extra = mid * cfg.spread_floor_bp * max(0, adding) // (bound * BP)
            if side == "buy":
                price = min(math.floor(mid - half - extra), bid_at(mid, NEAR_BP), mid - 1, buy_max)
                price = min(usdt - FEE_MICROS, max(buy_edge, price))
                if price < buy_edge:
                    continue
                held = usdt // (price + FEE_MICROS)
            else:
                price = max(math.ceil(mid + half + extra), ask_at(mid, NEAR_BP), mid + 1, sell_min)
                price = min(sell_edge, price)
                held = btc // SATS_PER_LOT
            if held:
                quotes[side] = Quote(side, price, min(cfg.defensive_lots, held))
        return quotes

    def far_quote(self, side, mid, normal, band, btc, usdt, past, buy_edge, sell_edge):
        cfg = self.cfg
        if past >= cfg.defensive_far_extra_lots * SATS_PER_LOT:
            return None
        buy_max, sell_min = band
        half = mid * normal * cfg.defensive_far_spread_multiple
        if side == "buy":
            price = min(usdt - FEE_MICROS, max(buy_edge, min(math.floor(mid - half), mid - 1, buy_max)))
            held = usdt // (price + FEE_MICROS) if price >= buy_edge else 0
        else:
            price = min(sell_edge, max(math.ceil(mid + half), mid + 1, sell_min))
            held = btc // SATS_PER_LOT
        return Quote(side, price, 1) if held else None

    def far_sides(self, held_sats):
        bound = self.cfg.inventory_limit_lots * SATS_PER_LOT
        return {side for side in SIDES if (held_sats if side == "buy" else -held_sats) >= bound}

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
