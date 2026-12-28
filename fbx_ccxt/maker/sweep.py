from ..client import Refusal, TransportError

SWEPT = 0
NOT_SWEPT = 3


def sweep(client, clock, log, bound_ms):
    end = clock.now_ms() + bound_ms
    ask = True
    while True:
        try:
            if ask:
                client.cancel_all()
                ask = False
                log("sweep_cancel_all")
            left = client.open_orders()
            if not left:
                log("swept", no_open_orders=True)
                return SWEPT
            ask = any(not o.queued for o in left)
        except (Refusal, TransportError) as e:
            log("sweep_failed", why=str(e))
        if clock.now_ms() >= end:
            log("not_swept", why="open orders may remain: cancel all on the page")
            return NOT_SWEPT
        clock.sleep(1)
