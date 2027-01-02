import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

from .signing import Nonces, sign

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
TIMESTAMP_RETRIES = 2
TIMESTAMP_WINDOW_S = 5


class TransportError(Exception):
    pass


class Refusal(Exception):
    def __init__(self, status, code, message, outcome=None, retry_after=None, body=None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.outcome = outcome
        self.retry_after = retry_after
        self.body = body if isinstance(body, dict) else {}


class TimestampError(Refusal):
    def __init__(self, refusal, skew_s):
        self.skew_s = skew_s
        self.clock_skew = skew_s is not None and abs(skew_s) > TIMESTAMP_WINDOW_S
        message = "exchange Date unavailable" if skew_s is None else f"clock skew of {skew_s} s"
        super().__init__(refusal.status, refusal.code, message, refusal.outcome, refusal.retry_after, refusal.body)

    def report(self, log):
        log("timestamp_refused", skew_s=self.skew_s, message=self.message)


@dataclass(frozen=True)
class Order:
    id: int
    side: str
    price: int
    lots: int
    queued: bool


@dataclass(frozen=True)
class Balance:
    usdt_available: int
    usdt_reserved: int
    btc_available: int
    btc_reserved: int
    fee_reserved: int


class SystemClock:
    def now_us(self):
        return time.time_ns() // 1000

    def now_ms(self):
        return time.time_ns() // 1_000_000

    def mono(self):
        return time.monotonic()

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)


class UrllibTransport:
    def __init__(self, timeout_s, ca_file=None):
        self.timeout_s = timeout_s
        self.context = ssl.create_default_context(cafile=ca_file or None)

    def send(self, method, url, body, headers):
        request = urllib.request.Request(url, data=body or None, method=method, headers=headers)
        context = self.context if url.startswith("https://") else None
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s, context=context) as answer:
                return answer.status, dict(answer.headers.items()), answer.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers.items()), e.read()
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TransportError(f"{method} {urllib.parse.urlsplit(url).path}: {type(e).__name__}") from e


class RateBudget:
    def __init__(self, per_second, burst, clock):
        self.per_second = per_second
        self.burst = burst
        self.clock = clock
        self.tokens = float(burst)
        self.at = clock.mono()

    def refill(self):
        now = self.clock.mono()
        self.tokens = min(float(self.burst), self.tokens + (now - self.at) * self.per_second)
        self.at = now

    def wait(self):
        self.refill()
        while self.tokens < 1.0:
            self.clock.sleep(max(0.001, (1.0 - self.tokens) / self.per_second))
            self.refill()

    def take(self):
        self.wait()
        self.tokens -= 1.0

    def empty(self):
        self.tokens = 0.0
        self.at = self.clock.mono()


def check_base(base):
    parts = urllib.parse.urlsplit(base)
    if parts.scheme == "https" and parts.hostname:
        return base.rstrip("/")
    if parts.scheme == "http" and parts.hostname in LOCAL_HOSTS:
        return base.rstrip("/")
    raise ValueError(f"{base} is not https, and plain http is only for this machine")


def number(text, name):
    if not isinstance(text, str) or not text.isdigit():
        raise Refusal(200, "answer", f"{name} is not a whole number: {text!r}")
    return int(text)


class Client:
    def __init__(self, base, key, transport, clock, budget):
        self.base = check_base(base)
        self.key = key
        self.transport = transport
        self.clock = clock
        self.budget = budget
        self.nonces = Nonces()
        self.generation = None

    def call(self, method, target, body=None, signed=True):
        raw = b"" if body is None else json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        headers = {"Accept": "application/json"}
        if raw:
            headers["Content-Type"] = "application/json"
        if not signed:
            return self.request(method, target, raw, headers)
        if self.generation is None:
            self.markets()
        timestamp = None
        for attempt in range(TIMESTAMP_RETRIES + 1):
            self.budget.take()
            now_us = self.clock.now_us()
            if now_us // 1000 == timestamp:
                self.clock.sleep(0.001)
                now_us = self.clock.now_us()
            nonce = self.nonces.next(now_us)
            timestamp = now_us // 1000
            headers.update({
                "FBX-Key": self.key.id,
                "FBX-Generation": self.generation,
                "FBX-Timestamp": str(timestamp),
                "FBX-Nonce": str(nonce),
                "FBX-Signature": sign(self.key.secret, self.generation, timestamp, nonce, method, target, raw),
            })
            try:
                return self.request(method, target, raw, headers)
            except Refusal as e:
                if (e.status, e.code) != (401, "timestamp"):
                    raise
                if attempt == TIMESTAMP_RETRIES:
                    raise TimestampError(e, self.exchange_skew_s()) from e

    def exchange_skew_s(self):
        before = self.clock.now_ms()
        try:
            status, headers, _ = self.transport.send("GET", self.base + "/v1/markets", b"", {"Accept": "application/json"})
        except TransportError:
            return None
        after = self.clock.now_ms()
        date = next((v for k, v in headers.items() if k.lower() == "date"), None)
        if not 200 <= status < 300 or not date:
            return None
        try:
            exchange_time = parsedate_to_datetime(date)
            if exchange_time.tzinfo is not None:
                return int(exchange_time.timestamp()) - (before + after) // 2000
        except (ValueError, OverflowError):
            return None
        return None

    def request(self, method, target, raw, headers):
        status, answer_headers, data = self.transport.send(method, self.base + target, raw, headers)
        try:
            value = json.loads(data) if data else None
        except ValueError:
            value = None
            if 200 <= status < 300:
                raise Refusal(status, "answer", "the answer is not JSON")
        if 200 <= status < 300:
            return value
        value = value if isinstance(value, dict) else {}
        retry = {k.lower(): v for k, v in answer_headers.items()}.get("retry-after")
        retry_after = int(retry) if isinstance(retry, str) and retry.isdigit() else None
        raise Refusal(status, value.get("code") or f"http_{status}", value.get("message") or "", value.get("outcome"), retry_after, value)

    def markets(self):
        answer = self.call("GET", "/v1/markets", signed=False)
        if not isinstance(answer, dict) or not isinstance(answer.get("generation"), str):
            raise Refusal(200, "answer", "markets has no generation")
        self.generation = answer["generation"]
        return answer

    def balance(self):
        a = self.call("GET", "/v1/balance")
        return Balance(*(number(a.get(n), n) for n in ("usdt_available", "usdt_reserved", "btc_available", "btc_reserved", "fee_reserved")))

    def open_orders(self):
        a = self.call("GET", "/v1/orders/open")
        return [Order(int(o["id"]), o["side"], int(o["price"]), int(o["lots"]), any(q.get("request") == "cancel" for q in o.get("queued", [])))
                for o in a["orders"]]

    def place(self, client_id, side, price, lots, tif="gtc"):
        return self.call("POST", "/v1/orders", {"client_id": client_id, "side": side, "price": price, "lots": lots, "tif": tif})

    def cancel(self, order_id):
        return self.call("DELETE", f"/v1/orders/{int(order_id)}", {})

    def cancel_all(self):
        return self.call("DELETE", "/v1/orders", {})

    def cancel_after(self, body):
        return self.call("POST", "/v1/orders/cancel-after", body)

    def history(self, gen, seq, limit):
        return self.call("GET", f"/v1/history?from_gen={gen}&from_seq={int(seq)}&limit={int(limit)}")

    def faucet(self):
        return self.call("POST", "/v1/faucet")
