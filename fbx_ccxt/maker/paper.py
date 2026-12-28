from ..client import Balance, Order
from .quotes import FEE_MICROS, SATS_PER_LOT

USDT_MICROS = 10_000_000_000
BTC_SATS = 10_000_000


class PaperExchange:
    def __init__(self, public, budget):
        self.public = public
        self.budget = budget
        self.orders = {}
        self.next_id = 1

    def markets(self):
        return self.public.markets()

    def open_orders(self):
        return list(self.orders.values())

    def balance(self):
        usdt = sum(o.price * o.lots + FEE_MICROS for o in self.orders.values() if o.side == "buy")
        btc = sum(o.lots * SATS_PER_LOT for o in self.orders.values() if o.side == "sell")
        return Balance(USDT_MICROS - usdt, usdt, BTC_SATS - btc, btc, 0)

    def place(self, client_id, side, price, lots):
        self.budget.take()
        order = Order(self.next_id, side, price, lots, False)
        self.next_id += 1
        self.orders[order.id] = order
        return {"reply": "accepted", "order": order.id}

    def cancel(self, order_id):
        self.budget.take()
        del self.orders[order_id]
        return {"reply": "cancelled", "order": order_id}

    def cancel_all(self):
        gone = list(self.orders)
        self.orders.clear()
        return {"cancelled": gone, "queued": []}
