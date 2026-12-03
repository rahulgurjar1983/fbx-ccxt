import dataclasses
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone

from ..client import Refusal, TransportError
from .quotes import SATS_PER_LOT, apart, buy_room_lots, crosses, decimal_ticks, equity_micro, ladder, sell_room_lots

EXIT_STOPPED = 0
EXIT_CONFIG = 2
EXIT_FAULT = 3
EXIT_LIMIT = 4
SIDES = ("buy", "sell")
MICRO = 1_000_000
GONE = {"unknown_order", "already_filled", "already_cancelled", "already_expired"}
SKIP_PLACE = {"collar", "funds", "no_reference"}
WAIT = {"resuming", "records_unavailable", "records_unavailable_pending", "clock", "paused", "unavailable", "upstream_lost", "opening"}


class Stop(Exception):
    def __init__(self, exit_code, reason, **fields):
        super().__init__(reason)
        self.exit_code = exit_code
        self.reason = reason
        self.fields = fields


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


class Maker:
    def __init__(self, cfg, client, outside, clock, log, stop_requested):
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
        self.quoted_mid = {}
        self.dirty = set(SIDES)
        self.last_change_ms = None
        self.withdrawn = False
        self.paused_for = None
        self.strikes = 0
        self.unavailable_since = None
        self.last_client_id = 0
        self.day = None
        self.unknown_place = None

    def run(self):
        try:
            if self.stopping():
                self.log("stopped", exit=EXIT_STOPPED, reason="stop requested before start; nothing placed")
                return EXIT_STOPPED
            self.start()
            while True:
                if self.stopping():
                    raise Stop(EXIT_STOPPED, "stop requested")
                self.guarded_step()
                self.clock.sleep(self.cfg.loop_ms / 1000)
        except Stop as s:
            return self.shutdown(s)
        except Exception as e:
            return self.shutdown(Stop(EXIT_FAULT, "unexpected error", error=f"{type(e).__name__}: {e}"))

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
        self.log("starting", generation=self.generation, seal_ms=self.seal_ms, settings=settings)
        end = self.clock.now_ms() + self.cfg.max_unavailable_ms
        while self.deadline_ms is None:
            if self.clock.now_ms() > end:
                raise Stop(EXIT_FAULT, "the timer could not be armed")
            try:
                self.arm(self.clock.now_ms())
            except Refusal as r:
                if r.status != 429:
                    raise Stop(EXIT_FAULT, "the timer was refused", status=r.status, code=r.code) from r
                self.clock.sleep(r.retry_after or 1)
            if self.deadline_ms is None:
                self.clock.sleep(1)
        orders = self.client.open_orders()
        if orders:
            self.log("leftovers", orders=[o.id for o in orders])
            self.client.cancel_all()
            if not self.settle():
                raise Stop(EXIT_FAULT, "leftover orders did not go")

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
            if r.status == 429:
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
        if self.pending_arm is not None or now >= self.next_arm_ms:
            self.arm(now)
        left = self.deadline_ms - self.clock.now_ms()
        if left < self.cfg.rearm_margin_ms:
            raise Stop(EXIT_FAULT, "the timer was not re-armed in time", deadline_ms=self.deadline_ms, left_ms=left)

    def guarded_step(self):
        try:
            self.step()
            self.strikes = 0
            self.unavailable_since = None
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
            self.clock.sleep(r.retry_after if r.retry_after is not None else min(30, 2 ** self.strikes))
            return
        if r.status in (502, 503) and r.code in WAIT:
            self.on_unavailable(r.code, r.retry_after)
            return
        raise Stop(EXIT_FAULT, "a refusal this bot does not handle", status=r.status, code=r.code, message=r.message)

    def on_unavailable(self, why, retry_after):
        now = self.clock.now_ms()
        if self.unavailable_since is None:
            self.unavailable_since = now
        self.log("unavailable", why=why, for_ms=now - self.unavailable_since)
        if now == self.unavailable_since and (self.live or self.cancelling or self.unknown_place):
            try:
                self.pull("exchange_unavailable")
            except (Refusal, TransportError) as e:
                self.log("pull_failed", why=str(e))
        if now - self.unavailable_since > self.cfg.max_unavailable_ms:
            raise Stop(EXIT_FAULT, "the exchange stayed unavailable", why=why)
        self.clock.sleep(min(retry_after or 1, 5))

    def step(self):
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
            return
        self.resolve_unknown_place()
        orders = self.client.open_orders()
        self.reconcile(orders)
        balance = self.client.balance()
        self.check_loss(balance, mid)
        if self.paused_for is not None:
            self.log("resumed", after=self.paused_for)
            self.paused_for = None
        self.off_market(mid)
        self.quote(mid, band, balance)

    def judge(self, m, outside, why):
        if outside is None:
            return f"outside_{why}", None, None
        if self.clock.now_ms() - outside.at_ms > self.cfg.outside_max_age_ms:
            return "outside_stale", None, None
        mid = outside.mid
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

    def pull(self, reason):
        if self.paused_for != reason:
            self.log("paused", reason=reason)
            self.paused_for = reason
        if self.live or self.cancelling or self.unknown_place:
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
        self.quoted_mid = {}
        self.dirty = set(SIDES)

    def resolve_unknown_place(self):
        if self.unknown_place is None:
            return
        client_id, q = self.unknown_place
        self.log("place_resend", client_id=client_id, side=q.side, price=q.price, lots=q.lots)
        self.write_gate()
        try:
            answer = self.client.place(client_id, q.side, q.price, q.lots)
        except Refusal as r:
            if r.status == 409 and r.code in SKIP_PLACE:
                self.unknown_place = None
                self.log("place_refused", code=r.code, side=q.side, price=q.price, lots=q.lots)
                return
            if r.status == 409:
                raise Stop(EXIT_FAULT, "a place was refused", code=r.code, side=q.side, price=q.price) from r
            raise
        self.unknown_place = None
        self.took(answer, client_id, q)

    def took(self, answer, client_id, q):
        if not isinstance(answer, dict) or answer.get("reply") not in ("accepted", "queued") or not isinstance(answer.get("order"), int):
            raise Stop(EXIT_FAULT, "a place answer this bot does not know", answer=answer)
        self.live[answer["order"]] = Live(answer["order"], q.side, q.price, q.lots)
        self.log("placed", order=answer["order"], side=q.side, price=q.price, lots=q.lots, client_id=client_id)

    def reconcile(self, orders):
        seen = {o.id: o for o in orders}
        for oid, o in list(self.live.items()):
            if oid not in seen:
                del self.live[oid]
                self.dirty.add(o.side)
                self.log("fill_seen", order=oid, side=o.side, price=o.price, lots=o.lots, whole=True)
            elif seen[oid].lots < o.lots:
                self.live[oid] = dataclasses.replace(o, lots=seen[oid].lots)
                self.dirty.add(o.side)
                self.log("fill_seen", order=oid, side=o.side, price=o.price, lots=o.lots - seen[oid].lots, whole=False)
        for oid in list(self.cancelling):
            if oid not in seen:
                del self.cancelling[oid]
        for oid, o in seen.items():
            if oid not in self.live and oid not in self.cancelling:
                stray = Live(oid, o.side, o.price, o.lots)
                self.log("stray", order=oid, side=o.side, price=o.price, lots=o.lots)
                if o.queued:
                    self.cancelling[oid] = stray
                else:
                    self.live[oid] = stray
                    self.cancel_one(stray)

    def cancel_one(self, o):
        try:
            answer = self.client.cancel(o.id)
        except Refusal as r:
            if r.status == 409 and r.code in GONE:
                self.live.pop(o.id, None)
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
        self.log("cancelled" if reply == "cancelled" else "cancel_queued", order=o.id, side=o.side, price=o.price)

    def off_market(self, mid):
        for o in list(self.live.values()):
            if (o.side == "buy" and o.price >= mid) or (o.side == "sell" and o.price <= mid):
                self.log("off_market", order=o.id, side=o.side, price=o.price, mid=mid)
                self.dirty.add(o.side)
                self.cancel_one(o)

    def check_loss(self, balance, mid):
        btc = balance.btc_available + balance.btc_reserved
        equity = equity_micro(balance.usdt_available + balance.usdt_reserved, btc, mid)
        day = datetime.fromtimestamp(self.clock.now_ms() / 1000, tz=timezone.utc).date().isoformat()
        if self.day is None or self.day["day"] != day:
            self.day = self.load_day(day) or {"day": day, "equity_micro": equity, "btc_sats": btc}
            self.save_day()
            self.log("day", **self.day)
        loss = self.day["equity_micro"] - equity
        if loss > self.cfg.loss_limit_usdt * MICRO:
            raise Stop(EXIT_LIMIT, "the day's loss passed its limit", loss_micro=loss, limit_usdt=self.cfg.loss_limit_usdt)

    def load_day(self, day):
        try:
            with open(self.cfg.state_file, encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            raise Stop(EXIT_FAULT, "the state file is unreadable", error=str(e)) from e
        if not isinstance(state, dict) or state.get("day") != day:
            return None
        if not all(isinstance(state.get(k), int) for k in ("equity_micro", "btc_sats")):
            raise Stop(EXIT_FAULT, "the state file is not this bot's")
        return {"day": day, "equity_micro": state["equity_micro"], "btc_sats": state["btc_sats"]}

    def save_day(self):
        path = self.cfg.state_file
        fd = os.open(f"{path}.next", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.day, f)
        os.replace(f"{path}.next", path)

    def needs(self, side, mid, wanted):
        have = [o for o in self.live.values() if o.side == side]
        want = [q for q in wanted if q.side == side]
        if side in self.dirty:
            return True
        if not want:
            return bool(have)
        if not have:
            return True
        quoted = self.quoted_mid.get(side)
        return quoted is None or apart(mid, quoted, self.cfg.requote_bp)

    def quote(self, mid, band, balance):
        if self.day is None:
            return
        c = self.cfg
        btc = balance.btc_available + balance.btc_reserved
        live_sells = sum(o.lots for o in self.live.values() if o.side == "sell")
        buy_room = buy_room_lots(btc, self.day["btc_sats"], 0, c.inventory_limit_lots)
        sell_room = sell_room_lots(btc, self.day["btc_sats"], 0, c.inventory_limit_lots, balance.btc_available + live_sells * SATS_PER_LOT)
        wanted = ladder(mid, band[0], band[1], c.levels, c.lots, c.half_spread_bp, c.level_step_bp, buy_room, sell_room)
        need = [side for side in SIDES if self.needs(side, mid, wanted)]
        if not need:
            return
        if self.last_change_ms is not None and self.clock.now_ms() - self.last_change_ms < c.min_requote_ms:
            return
        before = self.quoted_mid.get("sell", self.quoted_mid.get("buy"))
        first = "sell" if before is not None and mid > before else "buy"
        self.wrote = False
        try:
            for side in sorted(need, key=lambda s: s != first):
                self.change_side(side, mid, wanted)
        finally:
            if self.wrote:
                self.last_change_ms = self.clock.now_ms()
                self.log("quotes", mid=mid, buy=self.book("buy"), sell=self.book("sell"))

    def change_side(self, side, mid, wanted):
        for o in [o for o in self.live.values() if o.side == side]:
            self.write_gate()
            self.wrote = True
            self.cancel_one(o)
        if any(o.side == side for o in self.cancelling.values()) or self.unknown_place:
            self.dirty.add(side)
            return
        retry = False
        for q in [q for q in wanted if q.side == side]:
            retry = self.place_quote(q) or retry
        if retry:
            self.dirty.add(side)
        else:
            self.dirty.discard(side)
            self.quoted_mid[side] = mid

    def book(self, side):
        return sorted(([o.price, o.lots] for o in self.live.values() if o.side == side), reverse=side == "buy")

    def write_gate(self):
        self.client.budget.wait()
        into = self.clock.now_ms() % self.seal_ms
        if into < self.cfg.phase_ms:
            self.clock.sleep((self.cfg.phase_ms - into) / 1000)

    def place_quote(self, q):
        mine = [*self.live.values(), *self.cancelling.values()]
        if crosses(q.side, q.price, [(o.side, o.price) for o in mine]):
            self.log("skip", why="would cross an own order", side=q.side, price=q.price)
            return True
        if len(mine) + 1 > self.cfg.max_open_orders:
            self.log("skip", why="open order cap", side=q.side, price=q.price)
            return False
        if sum(o.price * o.lots for o in mine) + q.price * q.lots > self.cfg.max_notional_usdt * MICRO:
            self.log("skip", why="notional cap", side=q.side, price=q.price)
            return False
        self.write_gate()
        self.wrote = True
        self.last_client_id = max(self.last_client_id + 1, self.clock.now_ms() * 1000)
        client_id = self.last_client_id
        try:
            answer = self.client.place(client_id, q.side, q.price, q.lots)
        except TransportError:
            self.unknown_place = (client_id, q)
            raise
        except Refusal as r:
            if r.status == 409 and r.code in SKIP_PLACE:
                self.log("place_refused", code=r.code, side=q.side, price=q.price, lots=q.lots)
                return False
            if r.status == 409:
                raise Stop(EXIT_FAULT, "a place was refused", code=r.code, side=q.side, price=q.price) from r
            if r.status in (502, 503) and r.outcome != "not_applied":
                self.unknown_place = (client_id, q)
            raise
        self.took(answer, client_id, q)
        return False

    def settle(self):
        end = self.clock.now_ms() + self.cfg.settle_ms
        while self.clock.now_ms() < end:
            try:
                orders = self.client.open_orders()
            except (Refusal, TransportError) as e:
                self.log("settle_read_failed", why=str(e))
                self.clock.sleep(1)
                continue
            if not orders:
                return True
            if any(not o.queued for o in orders):
                try:
                    self.client.cancel_all()
                except (Refusal, TransportError) as e:
                    self.log("cancel_all_failed", why=str(e))
            self.clock.sleep(max(self.seal_ms, 200) / 1000)
        return False

    def shutdown(self, stop):
        self.log("stopping", reason=stop.reason, exit=stop.exit_code, **stop.fields)
        sent = False
        for attempt in range(3):
            try:
                self.client.cancel_all()
                sent = True
                break
            except Refusal as r:
                self.log("cancel_all_failed", status=r.status, code=r.code, outcome=r.outcome)
                if r.status != 429 and r.outcome != "not_applied":
                    break
                self.clock.sleep(r.retry_after if r.retry_after is not None else min(5, 2 ** attempt))
            except TransportError as e:
                self.log("cancel_all_failed", why=str(e))
                break
        clean = self.settle()
        code = stop.exit_code
        if not clean and code == EXIT_STOPPED:
            code = EXIT_FAULT
        timer = "left armed: it lapses and cancels anything left" if self.deadline_ms is not None else "never armed"
        self.log("stopped", exit=code, cancel_all_sent=sent, no_open_orders=clean, timer=timer)
        return code
