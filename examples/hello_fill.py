import sys

from fbx_ccxt.client import Refusal

from examples.common import BASE, make_client, ticks


def main(base=BASE, transport=None, clock=None):
    client, clock = make_client(base, transport=transport, clock=clock)
    market = client.markets()
    book = client.call("GET", "/v1/book?depth=1", signed=False)
    if not book["asks"] or market["accepted"] is None:
        raise SystemExit("nothing for sale right now, or no reference price: try again in a minute")
    ask = book["asks"][0]["price"]
    price = min(ask + ask // 200, ticks(market["accepted"]["buy_max"]))
    start = market["watermark"]
    print(f"best ask {ask / 100:.2f} USDT, buying 10 lots (0.001 BTC) with a limit of {price / 100:.2f}")
    try:
        order = client.place(clock.now_us(), "buy", price, 10, "ioc")
    except Refusal as refusal:
        raise SystemExit(f"refused: {refusal}")
    print("order:", order["reply"], order["order"])
    seq = start["seq"]
    for _ in range(20):
        clock.sleep(1)
        page = client.history(start["gen"], seq, 100)
        for entry in page["entries"]:
            if entry["kind"] == "fill" and entry["body"]["order"] == order["order"]:
                body = entry["body"]
                print(f"filled {body['lots']} lots at {body['price'] / 100:.2f} USDT, fee {body['fee'] / 1e6} USDT")
                print("balance:", client.balance())
                return 0
        seq = page["next"]["seq"] if page["next"] else seq
    print("no fill within 20 seconds: the order lasts one batch, so it did not trade. Try again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
