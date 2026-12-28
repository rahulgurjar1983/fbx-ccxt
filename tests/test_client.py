import json
import os
import tempfile
import unittest

from fakes import ACCOUNT, KEY_ID, SECRET_HEX, FakeClock, FakeExchange

from fbx_ccxt.client import Client, RateBudget, Refusal
from fbx_ccxt.keyfile import KeyFileError, read_key
from fbx_ccxt.signing import Nonces, sign


def key_file(directory, mode=0o600, **changes):
    line = {"account": ACCOUNT, "id": KEY_ID, "scope": "trade", "secret": SECRET_HEX, **changes}
    path = os.path.join(directory, "key.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps(line))
    os.chmod(path, mode)
    return path


def client(clock, exchange, per_second=4, burst=4):
    with tempfile.TemporaryDirectory() as d:
        key = read_key(key_file(d))
    return Client("http://127.0.0.1:8080", key, exchange, clock, RateBudget(per_second, burst, clock))


class Signing(unittest.TestCase):
    def test_spec_1_part_2_vectors(self):
        secret = bytes.fromhex(SECRET_HEX)
        generation = "6f1c3e2a9b8d4f7e0a1b2c3d4e5f6071"
        body = b'{"client_id":7,"side":"buy","price":10500000,"lots":10,"tif":"gtc"}'
        self.assertEqual(sign(secret, generation, 1793869200000, 1793869200000001, "POST", "/v1/orders", body),
                         "1252049a923d4498ca93d69a64e31427ff1122d43f8fc11f15dd8c6ccaed3d64")
        target = "/v1/history?from_gen=6f1c3e2a9b8d4f7e0a1b2c3d4e5f6071&from_seq=1&limit=100"
        self.assertEqual(sign(secret, generation, 1793869200000, 1793869200000002, "GET", target, b""),
                         "91f21445ab91260b81c08b03ae166e8299fa23f93073ca7519afe60be18e36c9")

    def test_nonces_rise_even_when_the_clock_does_not(self):
        n = Nonces()
        self.assertEqual([n.next(5), n.next(5), n.next(3), n.next(9)], [5, 6, 7, 9])


class KeyFile(unittest.TestCase):
    def test_a_key_others_can_read_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(KeyFileError):
                read_key(key_file(d, mode=0o640))

    def test_a_key_with_other_fields_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(KeyFileError):
                read_key(key_file(d, extra="x"))

    def test_the_secret_is_not_in_the_key_repr(self):
        with tempfile.TemporaryDirectory() as d:
            key = read_key(key_file(d))
        self.assertNotIn(SECRET_HEX, repr(key))
        self.assertEqual(key.secret, bytes.fromhex(SECRET_HEX))


class Requests(unittest.TestCase):
    def test_signed_reads_and_writes_pass_the_exchange_checks(self):
        clock = FakeClock()
        fx = FakeExchange(clock)
        c = client(clock, fx)
        c.markets()
        self.assertEqual(c.open_orders(), [])
        answer = c.place(client_id=1, side="buy", price=8_000_000, lots=50)
        self.assertEqual(answer["reply"], "accepted")
        [order] = c.open_orders()
        self.assertEqual((order.side, order.price, order.lots, order.queued), ("buy", 8_000_000, 50, False))
        b = c.balance()
        self.assertEqual(b.usdt_reserved, 8_000_000 * 50 + 4_000)
        self.assertEqual(c.cancel_all()["cancelled"], [order.id])

    def test_a_refusal_carries_status_code_outcome_and_retry_after(self):
        clock = FakeClock()
        fx = FakeExchange(clock)
        fx.force("GET", "/v1/balance", 503, {"code": "resuming", "message": "m", "outcome": "not_applied"}, {"Retry-After": "2"})
        c = client(clock, fx)
        with self.assertRaises(Refusal) as caught:
            c.balance()
        r = caught.exception
        self.assertEqual((r.status, r.code, r.outcome, r.retry_after), (503, "resuming", "not_applied", 2))

    def test_an_engine_rejection_is_a_refusal_with_its_reject_name(self):
        clock = FakeClock()
        fx = FakeExchange(clock)
        c = client(clock, fx)
        with self.assertRaises(Refusal) as caught:
            c.place(client_id=1, side="buy", price=99_000_000, lots=1)
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "collar"))

    def test_the_budget_spaces_signed_requests(self):
        clock = FakeClock()
        fx = FakeExchange(clock)
        c = client(clock, fx, per_second=4, burst=4)
        start = clock.now_ms()
        for _ in range(12):
            c.open_orders()
        self.assertGreaterEqual(clock.now_ms() - start, 2000)
        self.assertEqual(fx.natural_429, 0)


if __name__ == "__main__":
    unittest.main()
