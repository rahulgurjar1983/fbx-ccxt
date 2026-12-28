import re
from dataclasses import dataclass, field

BP = 10_000
SATS_PER_LOT = 10_000
FEE_MICROS = 4_000
TICKS = re.compile(r"(0|[1-9][0-9]*)(?:\.([0-9]{1,2}))?")


@dataclass(frozen=True)
class Quote:
    side: str
    price: int
    lots: int
    level: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Level:
    offset_bp: int
    lots: int
    near_bp: int
    far_bp: int


def decimal_ticks(text):
    match = TICKS.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError(f"{text!r} is not a price in whole ticks of 0.01")
    ticks = int(match.group(1)) * 100 + int((match.group(2) or "").ljust(2, "0"))
    if ticks < 1:
        raise ValueError(f"{text!r} is under one tick")
    return ticks


def bid_at(mid, offset_bp):
    return mid * (BP - offset_bp) // BP


def ask_at(mid, offset_bp):
    return -((-mid * (BP + offset_bp)) // BP)


def apart(price, mid, bp):
    return abs(price - mid) * BP > bp * mid


def crosses(side, price, own):
    if side == "buy":
        return any(s == "sell" and price >= p for s, p in own)
    return any(s == "buy" and price <= p for s, p in own)


def ladder(mid, buy_max, sell_min, levels, lots, half_spread_bp, level_step_bp, buy_room, sell_room):
    table = [Level(half_spread_bp + i * level_step_bp, lots, 0, BP) for i in range(levels)]
    return quotes_for(mid, buy_max, sell_min, table, buy_room, sell_room, None, 0, 0)


def quotes_for(mid, buy_max, sell_min, table, buy_room, sell_room, usdt_micros, buy_extra_bp, sell_extra_bp):
    bids, asks = [], []
    bid_lots = ask_lots = cost = 0
    for i, level in enumerate(table):
        bid = min(bid_at(mid, level.offset_bp + buy_extra_bp), buy_max)
        ask = max(ask_at(mid, level.offset_bp + sell_extra_bp), sell_min)
        paid = cost + bid * level.lots + FEE_MICROS
        if 1 <= bid < mid and buy_room >= bid_lots + level.lots and (usdt_micros is None or paid <= usdt_micros):
            bids.append(Quote("buy", bid, level.lots, i))
            bid_lots += level.lots
            cost = paid
        if ask > mid and sell_room >= ask_lots + level.lots:
            asks.append(Quote("sell", ask, level.lots, i))
            ask_lots += level.lots
    return bids + asks


def too_near(side, price, mid, bp):
    return price > bid_at(mid, bp) if side == "buy" else price < ask_at(mid, bp)


def too_far(side, price, mid, bp):
    return price < bid_at(mid, bp) if side == "buy" else price > ask_at(mid, bp)


def skew_bp(inventory_sats, limit_lots, most_bp):
    size = min(abs(inventory_sats), limit_lots * SATS_PER_LOT)
    extra = most_bp * size // (limit_lots * SATS_PER_LOT) if limit_lots else 0
    return (extra, 0) if inventory_sats > 0 else (0, extra)


def decimal_text(ticks):
    return f"{ticks // 100}.{ticks % 100:02d}"


def size_text(lots):
    return f"{lots // BP}.{lots % BP:04d}"


def buy_room_lots(btc_total, start_btc, live_buy_lots, limit_lots):
    room = (limit_lots * SATS_PER_LOT - (btc_total - start_btc)) // SATS_PER_LOT - live_buy_lots
    return max(0, room)


def sell_room_lots(btc_total, start_btc, live_sell_lots, limit_lots, btc_available):
    room = (limit_lots * SATS_PER_LOT + (btc_total - start_btc)) // SATS_PER_LOT - live_sell_lots
    return max(0, min(room, btc_available // SATS_PER_LOT))


def equity_micro(usdt_micros, btc_sats, mid):
    return usdt_micros + btc_sats * mid // BP
