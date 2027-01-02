import dataclasses
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from ..client import Refusal, TimestampError, TransportError
from .inventory import InventoryQuotes
from .quotes import (FEE_MICROS, SATS_PER_LOT, apart, buy_room_lots, crosses, decimal_text, decimal_ticks, equity_micro, quotes_for,
                     sell_room_lots, size_text, skew_bp, too_far, too_near)
from .status import activity

EXIT_STOPPED = 0
EXIT_CONFIG = 2
EXIT_FAULT = 3
EXIT_LIMIT = 4
EXIT_CLOCK_SKEW = 5
SIDES = ("buy", "sell")
MICRO = 1_000_000
GONE = {"unknown_order", "already_filled", "already_cancelled", "already_expired"}
SKIP_PLACE = {"collar", "funds", "no_reference", "too_many_open", "book_full", "outcome_pending"}
ORDER_LIMIT_HOLD_MS = 1_800_000
DAY_MS = 86_400_000
RETRY_MAX_S = 30
FAUCET_ASKED, FAUCET_DONE = 2, 1
FAUCET_RETRY_LOW_MS = 60_000
FAUCET_RETRY_MS = 300_000
FAUCET_SETTLE_MS = 2_000
DAY_FIELDS = ("equity_micro", "btc_sats", "usdt_micros", "places", "fills", "fill_lots", "faucet", "claim_usdt", "claim_btc")


DAY_OPTIONAL = ("faucet_retry_ms", "claim_net_usdt", "claim_net_btc", "reserve_used", "defensive_since_ms", "stopped_since_ms")


class Stop(Exception):
    def __init__(self, exit_code, reason, **fields):
        super().__init__(reason)
        self.exit_code = exit_code
        self.reason = reason
        self.fields = fields


@contextmanager
def tolerate_timestamp(log):
    try:
        yield
    except TimestampError as e:
        e.report(log)
        if e.clock_skew:
            raise


def start_with_timestamp_retry(bot):
    while not bot.stopping():
        with tolerate_timestamp(bot.log):
            bot.start()
            return
        bot.beat()
        bot.clock.sleep(1)


class JsonLog:
    def __init__(self, stream, clock):
        self.stream = stream
        self.clock = clock

    def __call__(self, event, **fields):
        line = {"at_ms": self.clock.now_ms(), "event": event, **fields}
        self.stream.write(json.dumps(line, sort_keys=True, default=str) + "\n")
        self.stream.flush()


@dataclass(frozen=True)
class Live:
    id: int
    side: str
    price: int
    lots: int
    level: int | None = None


class Maker:
    def __init__(self, cfg, client, outside, clock, log, stop_requested, beat=lambda: None):
        self.cfg = cfg
        self.client = client
        self.outside = outside
        self.clock = clock
        self.log = log
        self.stop_requested = stop_requested
        self.live = {}
        self.cancelling = {}
        self.arm_no = 0
        self.deadline_ms = None
        self.next_arm_ms = 0
        self.pending_arm = None
        self.rediscovered = False
        self.generation = None
        self.seal_ms = 500
        self.table = cfg.table()
        self.inventory = InventoryQuotes(cfg) if cfg.operator_profile() else None
        self.funding_mid = None
        self.last_status = None
        self.last_mid = None
        self.holds = {}
        self.last_change_ms = None
        self.beat = beat
        self.mids = []
        self.jump_until_ms = 0
        self.room = {}
        self.unknown_seen = None
        self.no_orders_until_ms = 0
        self.tokens_milli = cfg.place_budget_burst * 1000
        self.tokens_at_ms = clock.now_ms()
        self.next_state_ms = 0
        self.withdrawn = False
        self.paused_for = None
        self.strikes = 0
        self.unavailable_since = None
        self.last_client_id = 0
        self.day = None
        self.unknown_place = None

    def run(self):
        if self.stopping():
            self.log("stopped", exit=EXIT_STOPPED, reason="stop requested before start; nothing placed")
            return EXIT_STOPPED
        try:
            with activity(self.cfg.state_file, self.clock) as publish:
                return self.run_active(publish)
        except OSError as e:
            self.log("stopped", exit=EXIT_FAULT, reason="could not hold the status lock", error=str(e))
            return EXIT_FAULT

    def run_active(self, publish):
        try:
            self.load_budget()
            self.wait_out_hard_stop(publish)
            start_with_timestamp_retry(self)
            while True:
                if self.stopping():
                    raise Stop(EXIT_STOPPED, "stop requested")
                with tolerate_timestamp(self.log):
                    if self.guarded_step():
                        publish()
                self.clock.sleep(self.cfg.loop_ms / 1000)
        except Stop as s:
            return self.shutdown(s)
        except TimestampError as e:
            return self.shutdown(Stop(EXIT_CLOCK_SKEW, e.message))
        except Exception as e:
            return self.shutdown(Stop(EXIT_FAULT, "unexpected error", error=f"{type(e).__name__}: {e}"))

    def utc_day(self, at_ms=None):
        return datetime.fromtimestamp((self.clock.now_ms() if at_ms is None else at_ms) / 1000, tz=timezone.utc).date().isoformat()

    def wait_out_hard_stop(self, publish):
        state = self.read_state()
        today = self.utc_day()
        if state is None or state.get("day") != today or not state.get("stopped_since_ms"):
            return
        self.log("mode", mode="stopped", since_ms=state["stopped_since_ms"], reason="the day's hard loss limit was passed; no order until the next UTC day", day=today)
        next_state = self.clock.now_ms() + self.cfg.state_every_ms
        while self.utc_day() == today:
            if self.stopping():
                raise Stop(EXIT_STOPPED, "stop requested")
            self.beat()
            publish()
            if self.clock.now_ms() >= next_state:
                next_state = self.clock.now_ms() + self.cfg.state_every_ms
                self.log("mode", mode="stopped", since_ms=state["stopped_since_ms"], day=today)
            self.clock.sleep(self.cfg.loop_ms / 1000)
        self.log("mode", mode="normal", reason="utc_day_rollover", stopped_since_ms=state["stopped_since_ms"])

    def stopping(self):
        return self.stop_requested() or os.path.exists(self.cfg.stop_file)

    def start(self):
        m = self.client.markets()
        terms = (m.get("tick"), m.get("lot"), "reference" in m, "accepted" in m, isinstance(m.get("seal_interval_ms"), int))
        if terms != ("0.01", "0.0001", True, True, True):
            raise Stop(EXIT_FAULT, "the market terms are not the ones this bot quotes for", terms=terms)
        self.generation = m["generation"]
        self.seal_ms = m["seal_interval_ms"]
        settings = {k: v for k, v in dataclasses.asdict(self.cfg).items() if k != "key_file"}
        self.log("dead_man", mode=self.cfg.dead_man, exception=self.cfg.dead_man_exception)
        self.log("starting", generation=self.generation, seal_ms=self.seal_ms, settings=settings)
        end = self.clock.now_ms() + self.cfg.max_unavailable_ms
        while self.cfg.dead_man == "exchange" and self.deadline_ms is None:
            self.beat()
            if self.clock.now_ms() > end:
                raise Stop(EXIT_FAULT, "the timer could not be armed")
            try:
                self.arm(self.clock.now_ms())
            except TimestampError as e:
                if e.clock_skew:
                    raise
                e.report(self.log)
            except Refusal as r:
                if r.status in (404, 405):
                    raise Stop(EXIT_CONFIG, "the exchange has no cancel-after timer, and the owner made it a hard gate", status=r.status) from r
                if r.status != 429:
                    raise Stop(EXIT_FAULT, "the timer was refused", status=r.status, code=r.code) from r
                self.clock.sleep(r.retry_after or 1)
            if self.deadline_ms is None:
                self.clock.sleep(1)
        orders = self.client.open_orders()
        if orders:
            self.log("leftovers", orders=[o.id for o in orders])
            self.client.cancel_all()
            if not self.settle(starting=True):
                raise Stop(EXIT_FAULT, "leftover orders did not go")
        if self.cfg.dead_man == "paper":
            self.clock.sleep(self.cfg.loop_ms / 1000)

    def arm(self, now):
        if self.pending_arm is None:
            body = {"timeout_ms": self.cfg.timer_ms, "expect": self.arm_no, "op": {"id": os.urandom(16).hex(), "at": now}}
            self.pending_arm = (body, now)
        body, sent_ms = self.pending_arm
        try:
            timer = self.client.cancel_after(body)
        except TransportError as e:
            self.log("arm_unanswered", why=str(e), op=body["op"]["id"])
            return
        except Refusal as r:
            found = r.body.get("timer")
            if r.status == 409 and r.code in ("arm_stale", "timer_lapsed") and self.deadline_ms is None and not self.rediscovered and isinstance(found, dict):
                self.rediscovered = True
                self.arm_no = int(found["arm"])
                self.pending_arm = None
                self.log("timer_found", arm=self.arm_no, state=found.get("state"))
                self.arm(self.clock.now_ms())
                return
            if r.status in (502, 503):
                self.log("arm_unanswered", status=r.status, code=r.code, op=body["op"]["id"])
                return
            if r.status in (404, 405, 429) or isinstance(r, TimestampError):
                raise
            raise Stop(EXIT_FAULT, "the timer was refused", status=r.status, code=r.code) from r
        if not isinstance(timer, dict) or timer.get("state") != "armed" or not isinstance(timer.get("arm"), int) or not isinstance(timer.get("deadline"), int):
            raise Stop(EXIT_FAULT, "the timer answer is not an armed timer", answer=timer)
        self.arm_no = timer["arm"]
        self.deadline_ms = min(timer["deadline"], sent_ms + self.cfg.timer_ms)
        self.next_arm_ms = now + self.cfg.rearm_every_ms
        self.pending_arm = None
        self.log("armed", arm=self.arm_no, deadline_ms=self.deadline_ms)

    def timer_step(self, now):
        try:
            if self.pending_arm is not None or now >= self.next_arm_ms:
                self.arm(now)
        except TimestampError as e:
            if not e.clock_skew:
                self.check_timer_margin(timestamp_error=e)
            raise
        self.check_timer_margin()

    def check_timer_margin(self, *, timestamp_error=None):
        left = self.deadline_ms - self.clock.now_ms()
        if left < self.cfg.rearm_margin_ms:
            if timestamp_error is not None:
                timestamp_error.report(self.log)
            raise Stop(EXIT_FAULT, "the timer was not re-armed in time", deadline_ms=self.deadline_ms, left_ms=left)

    def guarded_step(self):
        self.beat()
        try:
            self.step()
            self.strikes = 0
            self.unavailable_since = None
            return self.paused_for is None
        except TimestampError:
            raise
        except Refusal as r:
            self.on_refusal(r)
        except TransportError as e:
            self.on_unavailable(str(e), None)

    def on_refusal(self, r):
        if r.status == 429:
            self.strikes += 1
            self.log("rate_limited", strikes=self.strikes, retry_after=r.retry_after)
            if self.strikes >= self.cfg.max_rate_strikes:
                raise Stop(EXIT_FAULT, "rate limited repeatedly", strikes=self.strikes)
            self.clock.sleep(min(RETRY_MAX_S, r.retry_after if r.retry_after is not None else 2 ** self.strikes))
            return
        if r.status == 409 and r.code == "queue_full":
            self.strikes += 1
            self.log("queue_full", strikes=self.strikes)
            if self.strikes < self.cfg.max_rate_strikes:
                return
        if r.status >= 500:
            self.on_unavailable(r.code, r.retry_after)
            return
        raise Stop(EXIT_FAULT, "a refusal this bot does not handle", status=r.status, code=r.code, message=r.message)

    def on_unavailable(self, why, retry_after):
        now = self.clock.now_ms()
        if self.unavailable_since is None:
            self.unavailable_since = now
        self.log("unavailable", why=why, for_ms=now - self.unavailable_since)
        first_loss = self.unknown_place is not self.unknown_seen
        self.unknown_seen = self.unknown_place
        if self.live or (self.unknown_place and (now == self.unavailable_since or not first_loss)):
            try:
                self.pull("exchange_unavailable")
            except TimestampError:
                raise
            except (Refusal, TransportError) as e:
                self.log("pull_failed", why=str(e))
        bound = self.cfg.max_unavailable_ms if self.cfg.dead_man == "exchange" else self.cfg.host_max_unavailable_ms
        if now - self.unavailable_since > bound:
            raise Stop(EXIT_FAULT, "the exchange stayed unavailable", why=why)
        self.clock.sleep(min(retry_after or 1, 5))

    def step(self):
        if self.cfg.dead_man == "exchange":
            self.timer_step(self.clock.now_ms())
        m = self.client.markets()
        if m.get("generation") != self.generation:
            raise Stop(EXIT_FAULT, "the exchange's generation changed", was=self.generation, now=m.get("generation"))
        if isinstance(m.get("seal_interval_ms"), int) and m["seal_interval_ms"] > 0:
            self.seal_ms = m["seal_interval_ms"]
        outside, why = self.outside.read(self.clock.now_ms())
        reason, mid, band = self.judge(m, outside, why)
        if reason is not None:
            self.pull(reason)
            self.reconcile(self.client.open_orders())
            if self.cfg.faucet and self.cfg.dead_man != "paper":
                if mid is None:
                    reference = m.get("reference") or {}
                    mid = self.funding_mid
                    if mid is None and isinstance(reference, dict) and reference.get("price"):
                        mid = decimal_ticks(reference["price"])
                if mid is not None:
                    balance = self.client.balance()
                    self.open_day(balance, mid)
                    if self.day["faucet"] == FAUCET_ASKED:
                        balance = self.read_pending_faucet()
                    balance = self.claim_faucet(balance, mid)
                    self.report(balance, mid)
            return
        self.funding_mid = mid
        self.resolve_unknown_place()
        orders = self.client.open_orders()
        self.reconcile(orders)
        self.off_market(mid)
        balance = self.client.balance()
        self.open_day(balance, mid)
        if self.day["faucet"] == FAUCET_ASKED:
            balance = self.read_pending_faucet()
        self.check_loss(balance, mid)
        balance = self.claim_faucet(balance, mid)
        self.report(balance, mid)
        if self.paused_for is not None:
            self.log("resumed", after=self.paused_for)
            self.paused_for = None
        if self.inventory is None:
            self.quote(mid, band, balance)
        else:
            self.quote_inventory(outside.at_ms, mid, band, balance)

    def judge(self, m, outside, why):
        if outside is None:
            return f"outside_{why}", None, None
        if self.clock.now_ms() - outside.at_ms > self.cfg.outside_max_age_ms:
            return "outside_stale", None, None
        mid = outside.mid
        if self.jumped(mid):
            return "fast_move", mid, None
        ref, accepted = m.get("reference"), m.get("accepted")
        if not isinstance(ref, dict) or not isinstance(accepted, dict):
            return "no_reference", mid, None
        try:
            reference = decimal_ticks(ref.get("price"))
            band = (decimal_ticks(accepted.get("buy_max")), decimal_ticks(accepted.get("sell_min")))
        except ValueError as e:
            raise Stop(EXIT_FAULT, "the market's reference or band is unreadable", error=str(e)) from e
        limit = self.cfg.divergence_resume_bp if self.withdrawn else self.cfg.divergence_stop_bp
        if apart(reference, mid, limit):
            self.withdrawn = True
            return "divergence", mid, None
        self.withdrawn = False
        return None, mid, band

    def jumped(self, mid):
        now = self.clock.now_ms()
        if not self.cfg.jump_bp:
            return False
        self.mids = [(at, m) for at, m in self.mids if now - at <= self.cfg.jump_window_ms] + [(now, mid)]
        if any(apart(mid, m, self.cfg.jump_bp) for _, m in self.mids):
            self.log("fast_move", mid=decimal_text(mid), limit_bp=self.cfg.jump_bp, pause_ms=self.cfg.jump_pause_ms)
            self.jump_until_ms = now + self.cfg.jump_pause_ms
            self.mids = [(now, mid)]
        return now < self.jump_until_ms

    def pull(self, reason):
        if self.paused_for != reason:
            self.log("paused", reason=reason)
            self.paused_for = reason
        if self.live or self.unknown_place:
            self.log("pull", reason=reason, orders=sorted([*self.live, *self.cancelling]), unknown_place=bool(self.unknown_place))
            answer = self.client.cancel_all()
            self.unknown_place = None
            for oid in answer.get("cancelled", []):
                self.live.pop(oid, None)
                self.cancelling.pop(oid, None)
            for oid in answer.get("queued", []):
                o = self.live.pop(oid, None)
                if o is not None:
                    self.cancelling[oid] = o

    def resolve_unknown_place(self):
        if self.unknown_place is None:
            return
        client_id, q = self.unknown_place
        self.log("place_resend", client_id=client_id, side=q.side, price=q.price, lots=q.lots)
        self.write_gate()
        try:
            answer = self.client.place(client_id, q.side, q.price, q.lots)
        except Refusal as r:
            if r.status == 409 and self.skipped(r.code, q):
                self.unknown_place = None
                return
            if r.status == 409:
                raise Stop(EXIT_FAULT, "a place was refused", code=r.code, side=q.side, price=q.price) from r
            raise
        self.unknown_place = None
        self.took(answer, client_id, q)

    def took(self, answer, client_id, q):
        if not isinstance(answer, dict) or answer.get("reply") not in ("accepted", "queued") or not isinstance(answer.get("order"), int):
            raise Stop(EXIT_FAULT, "a place answer this bot does not know", answer=answer)
        self.live[answer["order"]] = Live(answer["order"], q.side, q.price, q.lots, q.level)
        self.log("placed", order=answer["order"], side=q.side, price=q.price, lots=q.lots, client_id=client_id)

    def reconcile(self, orders):
        seen = {o.id: o for o in orders}
        for oid, o in list(self.live.items()):
            if oid not in seen:
                del self.live[oid]
                self.note_fill(o, o.lots)
                self.log("fill_seen", order=oid, side=o.side, price=o.price, lots=o.lots, whole=True)
            elif seen[oid].lots < o.lots:
                self.live[oid] = dataclasses.replace(o, lots=seen[oid].lots)
                self.note_fill(o, o.lots - seen[oid].lots)
                self.log("fill_seen", order=oid, side=o.side, price=o.price, lots=o.lots - seen[oid].lots, whole=False)
        for oid, o in list(self.cancelling.items()):
            if oid not in seen:
                del self.cancelling[oid]
            elif seen[oid].lots < o.lots:
                self.cancelling[oid] = dataclasses.replace(o, lots=seen[oid].lots)
                self.note_fill(o, o.lots - seen[oid].lots)
        for oid, o in seen.items():
            if oid not in self.live and oid not in self.cancelling:
                stray = Live(oid, o.side, o.price, o.lots)
                self.log("stray", order=oid, side=o.side, price=o.price, lots=o.lots)
                if o.queued:
                    self.cancelling[oid] = stray
                else:
                    self.live[oid] = stray
                    self.cancel_one(stray, "stray")

    def note_fill(self, order, lots):
        if self.day is not None:
            self.day["fills"] += 1
            self.day["fill_lots"] += lots
            if self.day["faucet"] == FAUCET_ASKED:
                direction = 1 if order.side == "buy" else -1
                self.day["claim_net_btc"] += direction * lots * SATS_PER_LOT
                self.day["claim_net_usdt"] -= direction * lots * order.price + FEE_MICROS
        if self.inventory is not None and order.level is not None:
            self.inventory.fill(order.side, order.price, lots)
            self.next_state_ms = 0

    def cancel_one(self, o, why):
        try:
            answer = self.client.cancel(o.id)
        except Refusal as r:
            if r.status == 409 and r.code in GONE:
                self.live.pop(o.id, None)
                if r.code == "already_filled":
                    self.note_fill(o, o.lots)
                    self.log("fill_seen", order=o.id, side=o.side, price=o.price, lots=o.lots, whole=True)
                return
            raise
        reply = answer.get("reply") if isinstance(answer, dict) else None
        self.live.pop(o.id, None)
        if reply == "cancelled":
            self.cancelling.pop(o.id, None)
        elif reply == "queued":
            self.cancelling[o.id] = o
        else:
            raise Stop(EXIT_FAULT, "a cancel answer this bot does not know", answer=answer)
        self.log("cancelled" if reply == "cancelled" else "cancel_queued", order=o.id, side=o.side, price=o.price, why=why)

    def off_market(self, mid):
        for o in list(self.live.values()):
            if (o.side == "buy" and o.price >= mid) or (o.side == "sell" and o.price <= mid):
                self.log("off_market", order=o.id, side=o.side, price=o.price, mid=mid)
                self.cancel_one(o, "off_market")

    def open_day(self, balance, mid):
        btc = balance.btc_available + balance.btc_reserved
        usdt = balance.usdt_available + balance.usdt_reserved
        day = self.utc_day()
        if self.day is None or self.day["day"] != day:
            earlier = None
            if self.day is not None:
                self.state_line("day_end", balance, mid)
                earlier = self.day["defensive_since_ms"]
            self.day = self.load_day(day) or {
                "day": day, "equity_micro": equity_micro(usdt, btc, mid), "btc_sats": btc, "usdt_micros": usdt,
                "places": 0, "fills": 0, "fill_lots": 0, "faucet": 0, "claim_usdt": 0, "claim_btc": 0,
                **dict.fromkeys(DAY_OPTIONAL, 0),
            }
            self.next_state_ms = 0
            self.save_day()
            self.log("day", **self.day)
            if earlier:
                self.log("mode", mode="normal", reason="utc_day_rollover", defensive_since_ms=earlier)
            if self.day["defensive_since_ms"]:
                self.log("mode", mode="defensive", since_ms=self.day["defensive_since_ms"], resumed=True)

    def hard_limit_usdt(self):
        return self.cfg.loss_limit_usdt * (self.cfg.hard_loss_multiple if self.inventory is not None else 1)

    def defensive(self):
        return self.inventory is not None and bool(self.day["defensive_since_ms"])

    def mode(self):
        return "defensive" if self.defensive() else "normal"

    def check_loss(self, balance, mid):
        loss = self.loss_micro(balance, mid)
        hard = self.hard_limit_usdt()
        if loss > hard * MICRO:
            self.day["stopped_since_ms"] = self.clock.now_ms()
            raise Stop(EXIT_LIMIT, "the day's loss passed its hard limit", loss_micro=loss, limit_usdt=self.cfg.loss_limit_usdt, hard_limit_usdt=hard)
        if self.inventory is not None and loss > self.cfg.loss_limit_usdt * MICRO and not self.day["defensive_since_ms"]:
            self.day["defensive_since_ms"] = self.clock.now_ms()
            self.next_state_ms = 0
            self.save_day()
            self.log("mode", mode="defensive", since_ms=self.day["defensive_since_ms"], reason="the day's loss passed its limit", loss_micro=loss,
                     limit_usdt=self.cfg.loss_limit_usdt, hard_limit_usdt=hard)

    def loss_micro(self, balance, mid):
        held = equity_micro(balance.usdt_available + balance.usdt_reserved, balance.btc_available + balance.btc_reserved, mid)
        return equity_micro(self.day["usdt_micros"], self.day["btc_sats"], mid) - held

    def budget_status(self):
        if self.clock.now_ms() < self.no_orders_until_ms:
            return "exchange_hold"
        if self.inventory is not None:
            if self.day["places"] >= self.cfg.place_budget_day + self.cfg.reserve_places:
                return "exhausted"
            normal = self.day["places"] - self.day["reserve_used"]
            if normal >= self.cfg.place_budget_day or self.tokens_milli < 1000:
                return "minimum_quotes" if self.day["reserve_used"] < self.cfg.reserve_places else "paced"
        return "normal"

    def state_line(self, event, balance, mid):
        btc = balance.btc_available + balance.btc_reserved
        self.log(event, day=self.day["day"], mid=decimal_text(mid), places=self.day["places"], place_tokens=self.tokens_milli // 1000, fills=self.day["fills"],
                 fill_lots=self.day["fill_lots"], loss_micro=self.loss_micro(balance, mid), inventory_lots=(btc - self.day["btc_sats"]) // SATS_PER_LOT,
                 open_orders=len(self.live), usdt_micros=balance.usdt_available + balance.usdt_reserved, btc_sats=btc,
                 faucet_next_ms=self.faucet_next(), place_budget_status=self.budget_status(), reserve_used=self.day["reserve_used"],
                 hourly_budget=self.inventory.hour if self.inventory is not None else None, mode=self.mode(), mode_since_ms=self.day["defensive_since_ms"] or None)

    def report(self, balance, mid):
        self.refill_tokens()
        now = self.clock.now_ms()
        status = self.budget_status()
        if now >= self.next_state_ms or status != self.last_status:
            self.next_state_ms = now + self.cfg.state_every_ms
            self.last_status = status
            self.state_line("state", balance, mid)
            self.save_day()

    def faucet_next(self):
        if not self.cfg.faucet or self.cfg.dead_man == "paper":
            return None
        if self.day["faucet"] == FAUCET_DONE:
            start = datetime.fromisoformat(self.day["day"]).replace(tzinfo=timezone.utc)
            return int(start.timestamp()) * 1000 + DAY_MS
        return self.day["faucet_retry_ms"] or self.clock.now_ms()

    def open_snapshot(self):
        return tuple(sorted((o.id, o.lots) for o in (*self.live.values(), *self.cancelling.values())))

    def read_pending_faucet(self):
        before = self.open_snapshot()
        balance = self.client.balance()
        self.reconcile(self.client.open_orders())
        if before == self.open_snapshot():
            self.settle_faucet(balance)
        return balance

    def settle_faucet(self, balance):
        usdt = balance.usdt_available + balance.usdt_reserved - self.day["claim_usdt"] - self.day["claim_net_usdt"]
        btc = balance.btc_available + balance.btc_reserved - self.day["claim_btc"] - self.day["claim_net_btc"]
        if usdt > 0 and btc > 0:
            self.day["usdt_micros"] += usdt
            self.day["btc_sats"] += btc
            self.day["faucet"] = FAUCET_DONE
            self.log("faucet_settled", usdt_micros=usdt, btc_sats=btc)
        elif self.clock.now_ms() >= self.day["faucet_retry_ms"]:
            self.day["faucet"] = 0
        else:
            return
        self.next_state_ms = 0
        self.save_day()

    def claim_faucet(self, balance, mid):
        if not self.cfg.faucet or self.cfg.dead_man == "paper":
            return balance
        now = self.clock.now_ms()
        if self.day["faucet"] or now < self.day["faucet_retry_ms"]:
            return balance
        usdt = balance.usdt_available + balance.usdt_reserved
        btc = balance.btc_available + balance.btc_reserved
        low = usdt < 12 * (mid + FEE_MICROS) or btc < 12 * SATS_PER_LOT
        delay = FAUCET_RETRY_LOW_MS if low else FAUCET_RETRY_MS
        self.day.update(faucet=FAUCET_ASKED, claim_usdt=usdt, claim_btc=btc,
                        claim_net_usdt=0, claim_net_btc=0, faucet_retry_ms=now + delay)
        self.save_day()
        try:
            self.client.faucet()
            self.log("faucet_claimed")
        except Refusal as r:
            self.log("faucet_refused", status=r.status, code=r.code)
            if r.code == "faucet_used":
                self.day["faucet"] = FAUCET_DONE
            elif r.status < 500 or r.outcome == "not_applied":
                self.day["faucet"] = 0
            if r.retry_after is not None:
                self.day["faucet_retry_ms"] = now + max(FAUCET_SETTLE_MS, r.retry_after * 1000)
            if isinstance(r, TimestampError):
                self.save_day()
                raise
        except TransportError as e:
            self.log("faucet_unanswered", why=str(e))
        self.next_state_ms = 0
        self.save_day()
        if self.day["faucet"] == FAUCET_ASKED:
            self.reconcile(self.client.open_orders())
            balance = self.read_pending_faucet()
        return balance

    def read_state(self):
        try:
            with open(self.cfg.state_file, encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            raise Stop(EXIT_FAULT, "the state file is unreadable", error=str(e)) from e
        if not isinstance(state, dict) or not all(isinstance(state.get(k), int) for k in (*DAY_FIELDS, "tokens_milli", "tokens_at_ms", "no_orders_until_ms")):
            raise Stop(EXIT_FAULT, "the state file is not this bot's")
        return state

    def load_day(self, day):
        state = self.read_state()
        if state is None or state.get("day") != day:
            return None
        return {"day": day, **{k: state[k] for k in DAY_FIELDS}, **{k: state.get(k, 0) for k in DAY_OPTIONAL}}

    def load_budget(self):
        state = self.read_state()
        if state is not None:
            self.tokens_milli = state["tokens_milli"]
            self.tokens_at_ms = state["tokens_at_ms"]
            self.no_orders_until_ms = state["no_orders_until_ms"]
            if self.inventory is not None:
                self.inventory.restore(state.get("hourly_budget"), state.get("pending_inventory_fills", []))
        self.refill_tokens()

    def refill_tokens(self):
        now = self.clock.now_ms()
        earned = max(0, now - self.tokens_at_ms) * self.cfg.place_budget_day * 1000 // DAY_MS
        if earned > 0:
            self.tokens_milli = min(self.cfg.place_budget_burst * 1000, self.tokens_milli + earned)
            self.tokens_at_ms = now

    def spend_token(self):
        reserve = self.inventory is not None and self.budget_status() == "minimum_quotes"
        if reserve:
            self.day["reserve_used"] += 1
        else:
            self.tokens_milli -= 1000
        self.day["places"] += 1
        self.save_day()
        return reserve

    def refund_token(self, reserve):
        if reserve:
            self.day["reserve_used"] -= 1
        else:
            self.tokens_milli += 1000
        self.day["places"] -= 1

    def may_place(self, level, minimum=False):
        self.refill_tokens()
        if self.clock.now_ms() < self.no_orders_until_ms:
            return False
        if self.inventory is not None:
            status = self.budget_status()
            return status == "normal" or (minimum and status == "minimum_quotes")
        reserve = (len(self.table) - 1 - level) * (self.cfg.place_budget_burst // 10)
        return self.tokens_milli >= (reserve + 1) * 1000

    def save_day(self):
        path = self.cfg.state_file
        fd = os.open(f"{path}.next", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({**self.day, "tokens_milli": self.tokens_milli, "tokens_at_ms": self.tokens_at_ms,
                       "no_orders_until_ms": self.no_orders_until_ms,
                       "hourly_budget": self.inventory.hour if self.inventory is not None else None,
                       "pending_inventory_fills": self.inventory.fills if self.inventory is not None else []}, f)
        os.replace(f"{path}.next", path)

    def why_cancel(self, o, mid, wanted, extra):
        want = wanted.get((o.side, o.level))
        if want is None:
            return "no_room"
        level = self.table[o.level]
        if too_near(o.side, o.price, mid, level.near_bp + extra[o.side]):
            return "near"
        if not self.may_place(o.level) or self.held(o.side, o.level):
            return None
        if o.price != want.price and too_far(o.side, o.price, mid, level.far_bp + extra[o.side]):
            return "far"
        if o.lots * 100 < level.lots * self.cfg.refill_pct:
            return "refill"
        return None

    def held(self, side, level):
        return self.clock.now_ms() < self.holds.get((side, level), 0)

    def hold(self, side, level, for_ms):
        self.holds[(side, level)] = self.clock.now_ms() + for_ms

    def blocked(self, side, level):
        return any(o.side == side and o.level in (level, None) for o in self.cancelling.values())

    def quote(self, mid, band, balance):
        c = self.cfg
        btc = balance.btc_available + balance.btc_reserved
        usdt = balance.usdt_available + balance.usdt_reserved
        buy_room = buy_room_lots(btc, self.day["btc_sats"], 0, c.inventory_limit_lots)
        sell_room = sell_room_lots(btc, self.day["btc_sats"], 0, c.inventory_limit_lots, btc)
        self.room = {"buy": buy_room, "sell": sell_room}
        buy_extra, sell_extra = skew_bp(btc - self.day["btc_sats"], c.inventory_limit_lots, c.skew_bp)
        extra = {"buy": buy_extra, "sell": sell_extra}
        wanted = {(q.side, q.level): q for q in quotes_for(mid, band[0], band[1], self.table, buy_room, sell_room, usdt, buy_extra, sell_extra)}
        leaving = {o.id: why for o in self.live.values() if (why := self.why_cancel(o, mid, wanted, extra))}
        kept = {(o.side, o.level) for o in self.live.values() if o.id not in leaving}
        missing = []
        for key, q in wanted.items():
            if key in kept or self.held(*key) or self.blocked(*key):
                continue
            if self.afford(q):
                missing.append(q)
        if not leaving and not missing:
            return
        if self.last_change_ms is not None and self.clock.now_ms() - self.last_change_ms < c.min_requote_ms:
            return
        first = "sell" if self.last_mid is not None and mid > self.last_mid else "buy"
        self.wrote = False
        try:
            for side in sorted(SIDES, key=lambda s: s != first):
                self.change_side(side, leaving, missing)
        finally:
            self.last_mid = mid
            if self.wrote:
                self.last_change_ms = self.clock.now_ms()
                self.log("quotes", mid=decimal_text(mid), buy=self.book("buy"), sell=self.book("sell"), skew_bp=buy_extra - sell_extra)

    def quote_inventory(self, at_ms, mid, band, balance):
        now = self.clock.now_ms()
        btc = balance.btc_available + balance.btc_reserved
        usdt = balance.usdt_available + balance.usdt_reserved
        variance = self.inventory.variance(at_ms, mid)
        if self.inventory.update_hour(now, btc, usdt, mid):
            self.save_day()
        if self.last_change_ms is not None and now - self.last_change_ms < self.cfg.min_requote_ms:
            return
        status = self.budget_status()
        if status in ("exhausted", "exchange_hold", "paced"):
            return
        defensive = self.defensive()
        far = set()
        if defensive:
            reservation = mid
            held = btc - self.day["btc_sats"]
            wanted = self.inventory.defensive_targets(variance, mid, band, btc, usdt, held)
            far = self.inventory.far_sides(held)
        else:
            reservation, wanted = self.inventory.targets(variance, mid, band, btc, usdt, status == "minimum_quotes")
        bid = wanted.get("buy")
        self.room = {"buy": usdt // (bid.price + FEE_MICROS) if bid else 0, "sell": btc // SATS_PER_LOT}
        live = {o.side: o for o in self.live.values() if o.level == 0}
        self.wrote = False
        try:
            for side, q in wanted.items():
                if side not in live and not self.blocked(side, 0) and not self.held(side, 0):
                    self.place_quote(q)
            for side, o in live.items():
                q = wanted.get(side)
                if q is None and defensive:
                    self.write_gate()
                    self.wrote = True
                    self.cancel_one(o, "inventory_bound")
                    continue
                if q is None or self.held(side, 0) or not self.may_place(0):
                    continue
                if self.tokens_milli <= max(2, self.cfg.place_budget_burst // 10) * 1000:
                    continue
                distance = abs(q.price - mid)
                reason = None
                if defensive and side in far and (o.price > q.price if side == "buy" else o.price < q.price):
                    reason = "inventory_bound"
                elif too_near(side, o.price, mid, 3) and too_near(side, o.price, q.price, 0):
                    reason = "near"
                elif abs(o.price - mid) > max(3 * distance, mid * 36 // 10_000):
                    reason = "far"
                elif o.lots > q.lots or (o.lots < q.lots and o.lots * 2 < q.lots):
                    reason = "size"
                elif not defensive and self.inventory.hour[side]["spent"] >= self.inventory.hour[side]["limit"] and (
                    (side == "buy" and o.price > q.price) or (side == "sell" and o.price < q.price)
                ):
                    reason = "hourly_budget"
                if reason is None:
                    continue
                self.write_gate()
                self.wrote = True
                self.cancel_one(o, reason)
                if not self.inventory.fills and not self.blocked(side, 0):
                    self.place_quote(q)
        finally:
            if self.wrote:
                self.last_change_ms = self.clock.now_ms()
                self.log("quotes", mid=decimal_text(mid), buy=self.book("buy"), sell=self.book("sell"),
                         reservation_price=decimal_text(round(reservation)))
                if self.budget_status() != status:
                    self.next_state_ms = 0

    def change_side(self, side, leaving, missing):
        for o in [o for o in self.live.values() if o.side == side and o.id in leaving]:
            self.write_gate()
            self.wrote = True
            self.cancel_one(o, leaving[o.id])
        for q in missing:
            if q.side == side and not self.blocked(side, q.level) and not self.held(side, q.level):
                self.place_quote(q)

    def book(self, side):
        orders = sorted((o for o in self.live.values() if o.side == side), key=lambda o: o.price, reverse=side == "buy")
        return [f"{size_text(o.lots)} @ {decimal_text(o.price)}" for o in orders]

    def write_gate(self):
        self.client.budget.wait()
        into = self.clock.now_ms() % self.seal_ms
        if into < self.cfg.phase_ms:
            self.clock.sleep((self.cfg.phase_ms - into) / 1000)

    def afford(self, q):
        if self.may_place(q.level, minimum=q.lots == 1):
            return True
        self.log("budget_wait", side=q.side, level=q.level, place_tokens=self.tokens_milli // 1000)
        if self.inventory is None:
            self.hold(q.side, q.level, self.cfg.place_hold_ms)
        return False

    def place_quote(self, q):
        mine = [*self.live.values(), *self.cancelling.values()]
        if sum(o.lots for o in mine if o.side == q.side) + q.lots > self.room[q.side]:
            self.log("skip", why="inventory room, queued cancels included", side=q.side, price=q.price)
            return
        if crosses(q.side, q.price, [(o.side, o.price) for o in mine]):
            self.log("skip", why="would cross an own order", side=q.side, price=q.price)
            return
        cap = None
        if len(mine) + 1 > self.cfg.max_open_orders:
            cap = "open order cap"
        elif sum(o.price * o.lots for o in mine) + q.price * q.lots > self.cfg.max_notional_usdt * MICRO:
            cap = "notional cap"
        if cap is not None:
            self.log("skip", why=cap, side=q.side, price=q.price)
            self.hold(q.side, q.level, self.cfg.place_hold_ms)
            return
        if not self.afford(q):
            return
        self.write_gate()
        self.wrote = True
        self.last_client_id = max(self.last_client_id + 1, self.clock.now_ms() * 1000)
        client_id = self.last_client_id
        reserve = self.spend_token()
        try:
            answer = self.client.place(client_id, q.side, q.price, q.lots)
        except TransportError:
            self.unknown_place = (client_id, q)
            raise
        except Refusal as r:
            if r.status < 500 or r.outcome == "not_applied":
                self.refund_token(reserve)
            if r.status == 409 and self.skipped(r.code, q):
                return
            if r.status == 409:
                raise Stop(EXIT_FAULT, "a place was refused", code=r.code, side=q.side, price=q.price) from r
            if r.status >= 500 and r.outcome != "not_applied":
                self.unknown_place = (client_id, q)
            raise
        self.took(answer, client_id, q)

    def skipped(self, code, q):
        if code == "too_many_orders":
            self.tokens_milli = 0
            self.no_orders_until_ms = self.clock.now_ms() + ORDER_LIMIT_HOLD_MS
            self.save_day()
            self.log("place_hold", code=code, for_ms=ORDER_LIMIT_HOLD_MS)
            return True
        if code not in SKIP_PLACE:
            return False
        self.log("place_refused", code=code, side=q.side, price=q.price, lots=q.lots)
        self.hold(q.side, q.level, self.cfg.place_hold_ms)
        return True

    def settle(self, *, starting=False):
        end = self.clock.now_ms() + self.cfg.settle_ms
        while self.clock.now_ms() < end:
            self.beat()
            try:
                orders = self.client.open_orders()
            except (Refusal, TransportError) as e:
                if isinstance(e, TimestampError):
                    if starting or e.clock_skew:
                        raise
                    e.report(self.log)
                self.log("settle_read_failed", why=str(e))
                self.clock.sleep(1)
                continue
            if not orders:
                return True
            if any(not o.queued for o in orders):
                try:
                    self.client.cancel_all()
                except (Refusal, TransportError) as e:
                    if isinstance(e, TimestampError):
                        if starting or e.clock_skew:
                            raise
                        e.report(self.log)
                    self.log("cancel_all_failed", why=str(e))
            self.clock.sleep(max(self.seal_ms, 200) / 1000)
        return False

    def shutdown(self, stop):
        self.log("stopping", reason=stop.reason, exit=stop.exit_code, **stop.fields)
        sent = False
        code = stop.exit_code
        for attempt in range(3):
            try:
                self.client.cancel_all()
                sent = True
                break
            except Refusal as r:
                self.log("cancel_all_failed", status=r.status, code=r.code, outcome=r.outcome)
                if isinstance(r, TimestampError):
                    r.report(self.log)
                    if r.clock_skew:
                        code = EXIT_CLOCK_SKEW
                        break
                    self.clock.sleep(1)
                    continue
                if r.status != 429 and r.outcome != "not_applied":
                    break
                self.clock.sleep(min(5, r.retry_after if r.retry_after is not None else 2 ** attempt))
            except TransportError as e:
                self.log("cancel_all_failed", why=str(e))
                break
        try:
            clean = self.settle()
        except TimestampError as e:
            e.report(self.log)
            clean = False
            if e.clock_skew:
                code = EXIT_CLOCK_SKEW
        if not clean and code == EXIT_STOPPED:
            code = EXIT_FAULT
        timer = "left armed: it lapses and cancels anything left" if self.deadline_ms is not None else "never armed"
        try:
            if self.day is not None:
                self.save_day()
        except OSError as e:
            self.log("state_not_saved", why=type(e).__name__)
        self.log("stopped", exit=code, cancel_all_sent=sent, no_open_orders=clean, timer=timer)
        return code
