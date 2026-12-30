import os
import sys

from fbx_ccxt.client import Refusal
from fbx_ccxt.keyfile import NO_ACCOUNT, Key

from examples.common import BASE, make_client, ticks

SPREAD_BP = 15
MOVE_BP = 10
LOTS = 10
POLL_S = 5
MAX_ORDERS = 1500


def key_from_env():
    if "FBX_KEY" in os.environ and "FBX_SECRET" in os.environ:
        return Key(NO_ACCOUNT, os.environ["FBX_KEY"], "trade", bytes.fromhex(os.environ["FBX_SECRET"]))
    return None


def main(base=BASE, rounds=None, transport=None, clock=None, key=None):
    client, clock = make_client(base, key or key_from_env(), transport, clock)
    anchor, placed, n = None, 0, 0
    try:
        while rounds is None or n < rounds:
            n += 1
            market = client.markets()
            if market["reference"] is None:
                clock.sleep(POLL_S)
                continue
            ref = ticks(market["reference"]["price"])
            if anchor is None or abs(ref - anchor) * 10_000 >= MOVE_BP * anchor:
                if placed + 2 > MAX_ORDERS:
                    print("order budget for this run used up, stopping")
                    break
                client.cancel_all()
                bid, ask = ref - ref * SPREAD_BP // 10_000, ref + ref * SPREAD_BP // 10_000
                for side, price in (("buy", bid), ("sell", ask)):
                    try:
                        client.place(clock.now_us() + placed, side, price, LOTS, "gtc")
                        placed += 1
                    except Refusal as refusal:
                        print(f"{side} refused: {refusal}")
                anchor = ref
                print(f"quoting {bid / 100:.2f} / {ask / 100:.2f} around {ref / 100:.2f}")
            clock.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    finally:
        client.cancel_all()
        print("quotes cancelled; balance:", client.balance())
    return 0


if __name__ == "__main__":
    sys.exit(main())
