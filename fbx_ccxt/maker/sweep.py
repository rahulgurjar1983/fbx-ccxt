from ..client import Refusal, TransportError

SWEPT = 0
NOT_SWEPT = 3


def sweep(client, clock, log, bound_ms):
    end = clock.now_ms() + bound_ms
    wait = 1
    while True:
        try:
            left = client.open_orders()
            if not left:
                log("swept", no_open_orders=True)
                return SWEPT
            client.cancel_all()
            log("sweep_cancel_all", orders=[o.id for o in left])
        except (Refusal, TransportError) as e:
            log("sweep_failed", why=str(e))
            wait = min(5, wait + 1)
        if clock.now_ms() >= end:
            log("not_swept", why="open orders may remain: cancel all on the page")
            return NOT_SWEPT
        clock.sleep(wait)
