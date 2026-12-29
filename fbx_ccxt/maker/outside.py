import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from ..client import TransportError
from .quotes import apart, decimal_ticks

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


def parse_ticker(raw):
    try:
        answer = json.loads(raw)
        [pair] = answer["result"].values()
        bid, ask = Decimal(pair["b"][0]), Decimal(pair["a"][0])
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, InvalidOperation):
        return None
    if answer.get("error") or not (bid.is_finite() and ask.is_finite()) or not 0 < bid <= ask:
        return None
    return int((bid + ask) * 50)


class KrakenTicker:
    def __init__(self, url, transport):
        self.url = url
        self.transport = transport

    def mid(self):
        try:
            status, _, raw = self.transport.send("GET", self.url, b"", {"Accept": "application/json", "User-Agent": "fbx-maker"})
        except TransportError:
            return None
        return parse_ticker(raw) if status == 200 else None


class CrossChecked:
    def __init__(self, first, second, apart_bp, every_ms, max_age_ms):
        self.first = first
        self.second = second
        self.apart_bp = apart_bp
        self.every_ms = every_ms
        self.max_age_ms = max_age_ms
        self.next_ms = 0
        self.seen = None

    def read(self, now_ms):
        if now_ms >= self.next_ms:
            self.next_ms = now_ms + self.every_ms
            mid = self.second.mid()
            if mid is not None:
                self.seen = (mid, now_ms)
        outside, why = self.first.read(now_ms)
        if outside is None:
            return None, why
        if self.seen is None or now_ms - self.seen[1] > self.max_age_ms:
            return None, "cross_missing"
        if apart(self.seen[0], outside.mid, self.apart_bp):
            return None, "cross_apart"
        return outside, why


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
