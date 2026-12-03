import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fbx_ccxt.client import Client, RateBudget, Refusal, SystemClock, UrllibTransport
from fbx_ccxt.keyfile import read_key
from fbx_ccxt.maker.outside import CoinbaseBook
from fbx_ccxt.maker.quotes import SATS_PER_LOT, ask_at, bid_at

TAKER_LOTS = 10


def fail(message):
    print(f"FAIL: {message}", flush=True)
    sys.exit(1)


def ok(message):
    print(f"PASS: {message}", flush=True)


def env(name):
    value = os.environ.get(name)
    if not value:
        fail(f"{name} is required")
    return value


def wait_for(what, check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = check()
        if found:
            return found
        time.sleep(0.2)
    fail(f"{what} did not happen within {seconds} s")


def bot_log(path):
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            fail(f"the bot wrote a line that is not JSON: {line!r}")
    return events


def history(client, start):
    entries, gen, seq = [], start["gen"], start["seq"]
    while True:
        page = client.history(gen, seq, 1000)
        entries += page["entries"]
        if not page.get("next") or not page["entries"]:
            return entries
        gen, seq = page["next"]["gen"], page["next"]["seq"]


def main():
    base = env("FBX_E2E_BASE")
    work = Path(env("FBX_E2E_DIR"))
    maker_key_file, taker_key_file = env("FBX_E2E_MAKER_KEY"), env("FBX_E2E_TAKER_KEY")
    outside_url, outside_ca = env("FBX_E2E_OUTSIDE_URL"), env("FBX_E2E_OUTSIDE_CA")
    clock = SystemClock()
    taker = Client(base, read_key(taker_key_file), UrllibTransport(5.0), clock, RateBudget(4, 4, clock))
    markets = taker.markets()
    start = markets["watermark"]
    outside, reason = CoinbaseBook(outside_url, UrllibTransport(5.0, outside_ca), 5000).read(clock.now_ms())
    if outside is None:
        fail(f"the outside book gave no mid: {reason}")
    want_bid, want_ask = bid_at(outside.mid, 50), ask_at(outside.mid, 50)

    config = work / "maker.toml"
    stop_file, log_path = work / "STOP", work / "maker.log"
    settings = {"base_url": base, "environment": "certification", "key_file": maker_key_file, "state_file": str(work / "state.json"),
                "stop_file": str(stop_file), "outside_url": outside_url, "outside_ca": outside_ca}
    config.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in settings.items()), encoding="utf-8")
    with open(log_path, "w", encoding="utf-8") as log:
        bot = subprocess.Popen([sys.executable, "-m", "fbx_ccxt.maker", "--config", str(config)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                               env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": str(ROOT)})
    try:
        quotes = wait_for("two-sided quotes", lambda: next((e for e in bot_log(log_path) if e["event"] == "quotes" and e["buy"] and e["sell"]), None), 90)
        if quotes["buy"][0][0] != want_bid or quotes["sell"][0][0] != want_ask:
            fail(f"quotes {quotes} are not bid {want_bid} and ask {want_ask} around the outside mid {outside.mid}")
        ok(f"the bot quotes both sides around the outside mid {outside.mid}: bid {want_bid}, ask {want_ask}, {quotes['buy'][0][1]} lots each")

        before = taker.balance().btc_available
        taker.place(client_id=clock.now_ms(), side="buy", price=want_ask, lots=TAKER_LOTS, tif="ioc")
        wait_for("the taker's fill", lambda: taker.balance().btc_available == before + TAKER_LOTS * SATS_PER_LOT, 30)
        ok(f"a second account's buy of {TAKER_LOTS} lots at {want_ask} filled against the bot's ask")

        def requoted():
            events = bot_log(log_path)
            seen = next((i for i, e in enumerate(events) if e["event"] == "fill_seen"), None)
            if seen is None:
                return None
            return next((e for e in events[seen:] if e["event"] == "placed" and e["side"] == "sell"), None)

        again = wait_for("a re-quote after the fill", requoted, 30)
        ok(f"the bot saw the fill and placed a new ask at {again['price']} for {again['lots']} lots")
    finally:
        if bot.poll() is None:
            bot.kill()
        bot.wait()
    killed_ms = clock.now_ms()
    armed = [e for e in bot_log(log_path) if e["event"] == "armed"]
    if not armed:
        fail("the bot never logged an armed timer")
    deadline = armed[-1]["deadline_ms"]
    if not killed_ms < deadline <= killed_ms + 30_000:
        fail(f"the last committed deadline {deadline} is not within 30 s after the kill at {killed_ms}")
    ok(f"the bot was killed at {killed_ms}; its timer's deadline is {deadline - killed_ms} ms later")

    maker = Client(base, read_key(maker_key_file), UrllibTransport(5.0), clock, RateBudget(4, 4, clock))
    maker.markets()
    while clock.now_ms() < deadline + 3_000:
        time.sleep(0.2)
    wait_for("the exchange cancelling the bot's orders", lambda: maker.open_orders() == [], 15)
    gone_ms = clock.now_ms()
    ok(f"after the deadline the exchange holds no open order of the bot ({gone_ms - deadline} ms after it)")
    try:
        maker.place(client_id=clock.now_ms(), side="buy", price=want_bid, lots=1)
        fail("a place after the lapse was accepted")
    except Refusal as r:
        if (r.status, r.code) != (409, "held"):
            fail(f"a place after the lapse was refused {r.status} {r.code}, not 409 held")
    ok("a place after the lapse is refused 409 held: the timer, not the bot, cancelled")

    entries = history(maker, start)
    accepted = [e for e in entries if e["kind"] == "order_accepted"]
    sides = {e["body"]["side"] for e in accepted}
    fills = [e for e in entries if e["kind"] == "fill"]
    cancel_alls = [e for e in entries if e["kind"] == "cancel_all"]
    last_accept = max(i for i, e in enumerate(entries) if e["kind"] == "order_accepted")
    lapse = [e for e in entries[last_accept:] if e["kind"] == "cancel_all" and e["body"].get("cancelled")]
    if sides != {"buy", "sell"} or not fills or not lapse:
        fail(f"history: sides {sides}, {len(fills)} fills, {len(cancel_alls)} cancel_alls, {len(lapse)} after the last accept that cancelled orders")
    ok(f"the journal has the bot's buys and sells, {len(fills)} fill(s), and a cancel_all after its last order that cancelled {lapse[-1]['body']['cancelled']}")
    print("PASS: maker end-to-end", flush=True)


if __name__ == "__main__":
    main()
