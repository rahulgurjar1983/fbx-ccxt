import json
import os
import subprocess
import sys

from fbx_ccxt.client import Refusal

from examples.common import BASE, make_client, ticks

POLL_S = 10
MAX_ORDERS = 1000
MAX_LOTS = 20
MIN_BP, MAX_BP = 5, 100

PROMPT = """You trade BTC/USDT on a test-money pilot exchange. Nothing here is real money.
Each turn you see the market and the weekly challenge against the operator's bot.
Answer with one JSON object and nothing else:
{{"action": "quote", "bid_bp": <5..100>, "ask_bp": <5..100>, "lots": <1..20>}} to rest a bid and an ask that many
basis points below and above the reference price, or {{"action": "hold"}} to rest nothing this turn.
Observation: {observation}
"""


def observe(client, market):
    ref = ticks(market["reference"]["price"])
    book = client.call("GET", "/v1/book?depth=1", signed=False)
    board = client.call("GET", "/v1/leaderboard?period=week&limit=5", signed=False)
    this_week = board.get("challenge", {}).get("this_week", {})
    bot = this_week.get("bot") or {}
    balance = client.balance()
    return {
        "reference": ref / 100,
        "best_bid": book["bids"][0]["price"] / 100 if book["bids"] else None,
        "best_ask": book["asks"][0]["price"] / 100 if book["asks"] else None,
        "usdt_available": balance.usdt_available / 1e6,
        "btc_available": balance.btc_available / 1e8,
        "bot_pnl_usdt": bot.get("pnl"),
        "accounts_ahead_of_bot": this_week.get("ahead"),
    }


def parse(answer):
    try:
        start, end = answer.index("{"), answer.rindex("}") + 1
        value = json.loads(answer[start:end])
    except ValueError:
        return {"action": "hold"}
    if not isinstance(value, dict) or value.get("action") != "quote":
        return {"action": "hold"}
    try:
        bid, ask, lots = int(value["bid_bp"]), int(value["ask_bp"]), int(value["lots"])
    except (KeyError, TypeError, ValueError):
        return {"action": "hold"}
    return {"action": "quote", "bid_bp": min(max(bid, MIN_BP), MAX_BP), "ask_bp": min(max(ask, MIN_BP), MAX_BP), "lots": min(max(lots, 1), MAX_LOTS)}


def decide(observation, think):
    return parse(think(PROMPT.format(observation=json.dumps(observation))))


def offline_think(prompt):
    return '{"action": "quote", "bid_bp": 15, "ask_bp": 15, "lots": 10}'


def command_think(command):
    def think(prompt):
        done = subprocess.run(command, input=prompt, capture_output=True, text=True, timeout=120, check=False)
        return done.stdout
    return think


def act(client, clock, ref, plan, placed):
    client.cancel_all()
    if plan["action"] != "quote":
        return placed
    for side, price in (("buy", ref - ref * plan["bid_bp"] // 10_000), ("sell", ref + ref * plan["ask_bp"] // 10_000)):
        try:
            client.place(clock.now_us() + placed, side, price, plan["lots"], "gtc")
            placed += 1
        except Refusal as refusal:
            print(f"{side} refused: {refusal}")
    return placed


def main(base=BASE, rounds=None, think=None, transport=None, clock=None, key=None):
    if think is None:
        command = os.environ.get("FBX_THINK_CMD")
        think = command_think(command.split()) if command else offline_think
    client, clock = make_client(base, key, transport, clock)
    placed, n = 0, 0
    try:
        while rounds is None or n < rounds:
            n += 1
            market = client.markets()
            if market["reference"] is None:
                clock.sleep(POLL_S)
                continue
            if placed + 2 > MAX_ORDERS:
                print("order budget for this run used up, stopping")
                break
            observation = observe(client, market)
            plan = decide(observation, think)
            print("turn", n, "plan", plan)
            placed = act(client, clock, ticks(market["reference"]["price"]), plan, placed)
            clock.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    finally:
        client.cancel_all()
        print("orders cancelled; balance:", client.balance())
    return 0


if __name__ == "__main__":
    sys.exit(main())
