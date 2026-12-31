import hashlib
import hmac
import json
from dataclasses import dataclass

START_MS = 1_800_000_000_000
GENERATION = "6f1c3e2a9b8d4f7e0a1b2c3d4e5f6071"
SECRET_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
KEY_ID = "0123456789abcdef0123456789abcdef"
ACCOUNT = "fedcba9876543210fedcba9876543210"
MID = 8_064_140
SATS_PER_LOT = 10_000
FEE_MICROS = 4_000
BP = 10_000


class FakeClock:
    def __init__(self, start_ms=START_MS):
        self.us = start_ms * 1000
        self.hooks = []
        self.slept = []

    def now_us(self):
        return self.us

    def now_ms(self):
        return self.us // 1000

    def mono(self):
        return self.us / 1_000_000

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.us += max(0, int(seconds * 1_000_000))
        for hook in list(self.hooks):
            hook()

    def advance_ms(self, ms):
        self.sleep(ms / 1000)


@dataclass
class Book:
    mid: int
    at_ms: int


class FakeOutside:
    def __init__(self, clock, mid=MID):
        self.clock = clock
        self.mid = mid
        self.frozen_at = None
        self.down = False
        self.reads = 0

    def freeze(self):
        self.frozen_at = self.clock.now_ms()

    def thaw(self):
        self.frozen_at = None

    def read(self, now_ms):
        self.reads += 1
        if self.down:
            return None, "unreachable"
        return Book(self.mid, self.frozen_at if self.frozen_at is not None else now_ms), "ok"


@dataclass
class FakeOrder:
    id: int
    side: str
    price: int
    lots: int
    client_id: int
    sealed: bool = False
    cancel_queued: bool = False


class FakeExchange:
    def __init__(self, clock, usdt_micros=10_000_000_000, btc_sats=10_000_000, reference=MID, collar_bp=1000, seal_ms=500):
        self.clock = clock
        self.secret = bytes.fromhex(SECRET_HEX)
        self.generation = GENERATION
        self.reference = reference
        self.collar_bp = collar_bp
        self.seal_ms = seal_ms
        self.usdt = usdt_micros
        self.btc = btc_sats
        self.orders = {}
        self.client_ids = {}
        self.next_id = 100
        self.last_nonce = 0
        self.tokens = 20_000
        self.token_at = clock.now_ms()
        self.timer = {"arm": 0, "state": "disarmed", "timeout_ms": 0, "deadline": None, "lapse": None}
        self.ops = {}
        self.forced = []
        self.lose_next = None
        self.requests = []
        self.max_open_seen = 0
        self.max_notional_seen = 0
        self.max_side_seen = 0
        self.max_open_after_place = 0
        self.self_trade_refusals = 0
        self.natural_429 = 0
        self.lapses = 0
        self.faucet_claims = 0
        self.faucet_used = False
        clock.hooks.append(self.tick)

    def force(self, method, path, status, body, headers=None, times=1):
        self.forced.append({"method": method, "path": path, "status": status, "body": body, "headers": headers or {}, "times": times})

    def band(self):
        if self.reference is None:
            return None
        buy_max = self.reference * (BP + self.collar_bp) // BP
        sell_min = -((-self.reference * (BP - self.collar_bp)) // BP)
        return buy_max, sell_min

    def held(self):
        return self.timer["state"] in ("lapsing", "held")

    def tick(self):
        t = self.timer
        if t["state"] == "armed" and self.clock.now_ms() >= t["deadline"]:
            t["state"] = "held"
            t["arm"] += 1
            t["lapse"] = t["arm"]
            self.lapses += 1
            self.cancel_everything()

    def lapse_now(self):
        self.timer["deadline"] = self.clock.now_ms()
        self.tick()

    def cancel_everything(self):
        cancelled, queued = [], []
        for o in list(self.orders.values()):
            if o.sealed:
                o.cancel_queued = True
                queued.append(o.id)
            else:
                self.release(o)
                del self.orders[o.id]
                cancelled.append(o.id)
        return cancelled, queued

    def release(self, o):
        if o.side == "buy":
            self.usdt += o.price * o.lots + FEE_MICROS
        else:
            self.btc += o.lots * SATS_PER_LOT

    def seal_all(self):
        for o in self.orders.values():
            o.sealed = True

    def outcome(self):
        for o in list(self.orders.values()):
            if o.cancel_queued:
                self.release(o)
                del self.orders[o.id]
            else:
                o.sealed = False

    def add_order(self, side, price, lots):
        o = FakeOrder(self.next_id, side, price, lots, -1)
        self.next_id += 1
        if side == "buy":
            self.usdt -= price * lots + FEE_MICROS
        else:
            self.btc -= lots * SATS_PER_LOT
        self.orders[o.id] = o
        self.note()
        return o.id

    def fill(self, order_id, lots, price=None):
        o = self.orders[order_id]
        if o.side == "buy":
            self.btc += lots * SATS_PER_LOT
            if lots == o.lots:
                self.usdt += FEE_MICROS
            if price is not None:
                self.usdt += (o.price - price) * lots
        else:
            self.usdt += (o.price if price is None else price) * lots
        o.lots -= lots
        if o.lots == 0:
            del self.orders[order_id]

    def open_side(self, side):
        return sorted((o for o in self.orders.values() if o.side == side), key=lambda o: o.id)

    def note(self):
        self.max_open_seen = max(self.max_open_seen, len(self.orders))
        self.max_notional_seen = max(self.max_notional_seen, sum(o.price * o.lots for o in self.orders.values()))
        for side in ("buy", "sell"):
            self.max_side_seen = max(self.max_side_seen, len(self.open_side(side)))

    def paths(self, method=None, path=None):
        return [r for r in self.requests if (method is None or r["method"] == method) and (path is None or r["path"] == path)]

    def answer(self, status, body, headers=None):
        base = {"watermark": {"gen": self.generation, "seq": 1}, "generation": self.generation}
        if isinstance(body, dict):
            body = {**base, **body}
        return status, headers or {}, json.dumps(body).encode()

    def refuse(self, status, code, message="refused", extra=None, headers=None):
        body = {"code": code, "message": message}
        if extra:
            body.update(extra)
        return self.answer(status, body, headers)

    def send(self, method, url, body, headers):
        target = url[url.index("/v1/"):]
        path = target.split("?", 1)[0]
        parsed = json.loads(body) if body else None
        self.requests.append({"at": self.clock.now_ms(), "method": method, "path": path, "body": parsed, "headers": {k.lower(): v for k, v in headers.items()}})
        self.tick()
        if self.lose_next and self.lose_next[0] == method and path == self.lose_next[1]:
            self.lose_next = None
            self.route(method, target, path, body, parsed, headers)
            return self.refuse(503, "records_unavailable_pending", extra={"outcome": "unknown"}, headers={"Retry-After": "1"})
        for f in self.forced:
            if f["times"] and f["method"] == method and path.startswith(f["path"]):
                f["times"] -= 1
                return f["status"], f["headers"], json.dumps(f["body"]).encode()
        return self.route(method, target, path, body, parsed, headers)

    def route(self, method, target, path, body, parsed, headers):
        if method == "GET" and path == "/v1/markets":
            return self.markets()
        problem = self.check_signature(method, target, body, headers)
        if problem:
            return problem
        if method == "GET" and path == "/v1/balance":
            return self.answer(200, {"usdt_available": str(self.usdt), "usdt_reserved": str(self.reserved_usdt()), "btc_available": str(self.btc),
                                     "btc_reserved": str(self.reserved_btc()), "btc_held": "0", "usdt_held": "0", "fee_reserved": "0"})
        if method == "GET" and path == "/v1/orders/open":
            return self.answer(200, {"orders": [{"id": o.id, "side": o.side, "price": o.price, "lots": o.lots, "tif": "gtc", "batch": None, "seq": o.id,
                                                 "fee_reserved": "0", "queued": [{"at": 1, "request": "cancel"}] if o.cancel_queued else []}
                                                for o in sorted(self.orders.values(), key=lambda o: o.id)]})
        if method == "POST" and path == "/v1/orders":
            return self.place(parsed)
        if method == "DELETE" and path == "/v1/orders":
            cancelled, queued = self.cancel_everything()
            return self.answer(200, {"cancelled": cancelled, "queued": queued})
        if method == "DELETE" and path.startswith("/v1/orders/"):
            return self.cancel(int(path.rsplit("/", 1)[1]))
        if method == "POST" and path == "/v1/orders/cancel-after":
            return self.cancel_after(body, parsed)
        if method == "POST" and path == "/v1/faucet":
            self.faucet_claims += 1
            if self.faucet_used:
                return self.refuse(409, "faucet_used")
            self.faucet_used = True
            self.usdt += 10_000_000_000
            self.btc += 10_000_000
            return self.answer(200, {"reply": "done"})
        return self.refuse(404, "not_found")

    def markets(self):
        band = self.band()
        ref = None if self.reference is None else {"price": f"{self.reference // 100}.{self.reference % 100:02d}", "time": "2027-01-15T08:00:00.000000Z"}
        accepted = None if band is None else {"buy_max": f"{band[0] // 100}.{band[0] % 100:02d}", "sell_min": f"{band[1] // 100}.{band[1] % 100:02d}"}
        return self.answer(200, {"market": "BTC/USDT", "tick": "0.01", "lot": "0.0001", "seal_interval_ms": self.seal_ms, "taker_fee_micros": FEE_MICROS,
                                 "max_lots": 10_000_000, "max_open_orders": 100, "reference": ref, "collar_percent": "10", "accepted": accepted})

    def reserved_usdt(self):
        return sum(o.price * o.lots + FEE_MICROS for o in self.orders.values() if o.side == "buy")

    def reserved_btc(self):
        return sum(o.lots * SATS_PER_LOT for o in self.orders.values() if o.side == "sell")

    def check_signature(self, method, target, body, headers):
        h = {k.lower(): v for k, v in headers.items()}
        for name in ("fbx-key", "fbx-generation", "fbx-timestamp", "fbx-nonce", "fbx-signature"):
            if name not in h:
                return self.refuse(401, "header")
        if h["fbx-generation"] != self.generation:
            return self.refuse(401, "generation")
        if abs(int(h["fbx-timestamp"]) - self.clock.now_ms()) > 5000:
            return self.refuse(401, "timestamp")
        if h["fbx-key"] != KEY_ID:
            return self.refuse(401, "key")
        message = "\n".join([h["fbx-generation"], h["fbx-timestamp"], h["fbx-nonce"], method, target, hashlib.sha256(body).hexdigest()]).encode()
        if not hmac.compare_digest(hmac.new(self.secret, message, hashlib.sha256).hexdigest(), h["fbx-signature"]):
            return self.refuse(401, "signature")
        now = self.clock.now_ms()
        self.tokens = min(20_000, self.tokens + (now - self.token_at) * 20)
        self.token_at = now
        if self.tokens < 1000:
            self.natural_429 += 1
            return self.refuse(429, "rate", headers={"Retry-After": "1"})
        self.tokens -= 1000
        nonce = int(h["fbx-nonce"])
        if nonce <= self.last_nonce:
            return self.refuse(401, "nonce")
        self.last_nonce = nonce
        return None

    def place(self, b):
        if b["client_id"] in self.client_ids:
            return self.answer(200, {"reply": "accepted", "order": self.client_ids[b["client_id"]]})
        if self.held():
            return self.refuse(409, "held")
        band = self.band()
        if band is None:
            return self.refuse(409, "no_reference")
        side, price, lots = b["side"], b["price"], b["lots"]
        if (side == "buy" and price > band[0]) or (side == "sell" and price < band[1]):
            return self.refuse(409, "collar")
        for o in self.orders.values():
            if (side == "buy" and o.side == "sell" and price >= o.price) or (side == "sell" and o.side == "buy" and price <= o.price):
                self.self_trade_refusals += 1
                return self.refuse(409, "self_trade")
        if side == "buy" and price * lots + FEE_MICROS > self.usdt:
            return self.refuse(409, "funds")
        if side == "sell" and lots * SATS_PER_LOT > self.btc:
            return self.refuse(409, "funds")
        oid = self.add_order(side, price, lots)
        self.orders[oid].client_id = b["client_id"]
        self.max_open_after_place = max(self.max_open_after_place, len(self.orders))
        self.client_ids[b["client_id"]] = oid
        return self.answer(200, {"reply": "accepted", "order": oid})

    def cancel(self, oid):
        o = self.orders.get(oid)
        if o is None:
            return self.refuse(409, "unknown_order")
        if o.sealed:
            o.cancel_queued = True
            return self.answer(200, {"reply": "queued", "order": oid})
        self.release(o)
        del self.orders[oid]
        return self.answer(200, {"reply": "cancelled", "order": oid})

    def cancel_after(self, raw, b):
        op = b["op"]["id"]
        if op in self.ops:
            first_raw, first = self.ops[op]
            if first_raw != raw:
                return self.refuse(409, "op_conflict")
            return self.answer(200, first)
        t = self.timer
        if b.get("resume"):
            return self.refuse(409, "not_held", extra={"timer": dict(t)})
        if t["state"] == "lapsing":
            return self.refuse(409, "held", extra={"timer": dict(t)})
        if b["expect"] != t["arm"]:
            code = "timer_lapsed" if t["lapse"] is not None and b["expect"] < t["lapse"] else "arm_stale"
            return self.refuse(409, code, extra={"timer": dict(t)})
        n = b["timeout_ms"]
        t["arm"] += 1
        if n == 0:
            t.update(state="disarmed", timeout_ms=0, deadline=None)
        else:
            t.update(state="armed", timeout_ms=n, deadline=self.clock.now_ms() + n)
        answer = dict(t)
        self.ops[op] = (raw, answer)
        return self.answer(200, answer)

    def disarms(self):
        return [r for r in self.paths("POST", "/v1/orders/cancel-after") if r["body"] and r["body"].get("timeout_ms") == 0]
