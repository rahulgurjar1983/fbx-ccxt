import json
from decimal import Decimal

from fbx_ccxt.client import Client, RateBudget, SystemClock, UrllibTransport
from fbx_ccxt.keyfile import NO_ACCOUNT, Key

BASE = "https://pilot.fbatchex.com"


def ticks(price_text):
    return int(Decimal(price_text) * 100)


def new_guest(base, transport):
    status, _, data = transport.send("POST", base + "/v1/guest", b"", {"Accept": "application/json"})
    if status != 200:
        code = json.loads(data).get("code") if data else None
        raise SystemExit(f"no guest key ({status} {code}). The daily guest allowance for this network may be used: sign up with an email at {base}/#signup, make a trade key in Account, and set FBX_KEY and FBX_SECRET.")
    answer = json.loads(data)
    return Key(NO_ACCOUNT, answer["id"], "trade", bytes.fromhex(answer["secret"]))


def make_client(base=BASE, key=None, transport=None, clock=None):
    transport = transport or UrllibTransport(10)
    clock = clock or SystemClock()
    return Client(base, key or new_guest(base, transport), transport, clock, RateBudget(10, 10, clock)), clock
