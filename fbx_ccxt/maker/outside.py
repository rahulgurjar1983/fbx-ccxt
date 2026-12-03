import json
from dataclasses import dataclass
from datetime import datetime

from ..client import TransportError
from .quotes import decimal_ticks

AHEAD_MS = 1000


@dataclass(frozen=True)
class Outside:
    mid: int
    at_ms: int


def best(levels):
    if not isinstance(levels, list) or not levels or not isinstance(levels[0], list) or not levels[0]:
        return None
    try:
        return decimal_ticks(levels[0][0])
    except ValueError:
        return None


def parse_book(raw, now_ms, max_age_ms):
    try:
        book = json.loads(raw)
        at_ms = int(datetime.fromisoformat(book["time"]).timestamp() * 1000)
    except (ValueError, KeyError, TypeError):
        return None, "unreadable"
    if book.get("auction_mode") is not False:
        return None, "auction"
    bid, ask = best(book.get("bids")), best(book.get("asks"))
    if bid is None or ask is None:
        return None, "one_side"
    if bid > ask:
        return None, "crossed"
    if now_ms - at_ms > max_age_ms:
        return None, "stale"
    if at_ms - now_ms > AHEAD_MS:
        return None, "ahead"
    mid = (bid + ask) // 2
    if mid < 1:
        return None, "zero"
    return Outside(mid, at_ms), "ok"


class CoinbaseBook:
    def __init__(self, url, transport, max_age_ms):
        self.url = url
        self.transport = transport
        self.max_age_ms = max_age_ms

    def read(self, now_ms):
        try:
            status, _, raw = self.transport.send("GET", self.url, b"", {"Accept": "application/json", "User-Agent": "fbx-maker"})
        except TransportError:
            return None, "unreachable"
        if status != 200:
            return None, f"http_{status}"
        return parse_book(raw, now_ms, max_age_ms=self.max_age_ms)
