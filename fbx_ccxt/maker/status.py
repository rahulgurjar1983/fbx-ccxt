import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone

NORMAL, DEFENSIVE, STOPPED, NO_STATE, INACTIVE = 0, 10, 11, 12, 13
PUBLISH_MS = 60_000
STALE_MS = 120_000


@contextmanager
def activity(state_file, clock, *, every_ms=PUBLISH_MS):
    fd = os.open(f"{state_file}.status", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.utime(fd, ns=(0, 0))
        last_ms = None

        def publish():
            nonlocal last_ms
            now = clock.now_ms()
            if last_ms is None or not 0 <= now - last_ms < every_ms:
                os.utime(fd, ns=(now * 1_000_000, now * 1_000_000))
                last_ms = now

        yield publish
    finally:
        os.close(fd)


def clock_text(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def live_status(state_file, now_ms, *, house=False):
    try:
        with open(f"{state_file}.status", "rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                at_ms = os.fstat(f.fileno()).st_mtime_ns // 1_000_000
                if not at_ms:
                    return "no state for today", NO_STATE
                if not 0 <= now_ms - at_ms <= STALE_MS:
                    return f"stale since {clock_text(at_ms)}", INACTIVE
                return status(state_file, now_ms, house=house)
    except OSError:
        pass
    return "stopped", INACTIVE


def status(state_file, now_ms, *, house=False):
    try:
        with open(state_file, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return "no state for today", NO_STATE
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
    if not isinstance(state, dict) or state.get("day") != today:
        return "no state for today", NO_STATE
    if state.get("stopped_since_ms"):
        why = "loss limit passed; trading again at the next UTC day" if house else "hard loss limit; quoting again at the next UTC day"
        return f"stopped since {clock_text(state['stopped_since_ms'])} ({why})", STOPPED
    if not house and state.get("defensive_since_ms"):
        return f"defensive since {clock_text(state['defensive_since_ms'])} (loss limit passed; normal quoting at the next UTC day)", DEFENSIVE
    return ("active" if house else "quoting normally"), NORMAL
