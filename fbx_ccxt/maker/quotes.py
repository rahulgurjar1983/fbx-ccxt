import re
from dataclasses import dataclass

BP = 10_000
SATS_PER_LOT = 10_000
TICKS = re.compile(r"(0|[1-9][0-9]*)(?:\.([0-9]{1,2}))?")


@dataclass(frozen=True)
class Quote:
    side: str
    price: int
    lots: int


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
    bids, asks = [], []
    for i in range(levels):
        offset = half_spread_bp + i * level_step_bp
        bid = min(bid_at(mid, offset), buy_max)
        ask = max(ask_at(mid, offset), sell_min)
        if bid >= 1 and bid < mid and buy_room >= lots * (len(bids) + 1):
            bids.append(Quote("buy", bid, lots))
        if ask > mid and sell_room >= lots * (len(asks) + 1):
            asks.append(Quote("sell", ask, lots))
    return bids + asks


def buy_room_lots(btc_total, start_btc, live_buy_lots, limit_lots):
    room = (limit_lots * SATS_PER_LOT - (btc_total - start_btc)) // SATS_PER_LOT - live_buy_lots
    return max(0, room)


def sell_room_lots(btc_total, start_btc, live_sell_lots, limit_lots, btc_available):
    room = (limit_lots * SATS_PER_LOT + (btc_total - start_btc)) // SATS_PER_LOT - live_sell_lots
    return max(0, min(room, btc_available // SATS_PER_LOT))


def equity_micro(usdt_micros, btc_sats, mid):
    return usdt_micros + btc_sats * mid // BP
