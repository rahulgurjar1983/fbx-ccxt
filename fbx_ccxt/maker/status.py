import json
from datetime import datetime, timezone

NORMAL, DEFENSIVE, STOPPED, NO_STATE = 0, 10, 11, 12


def clock_text(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def status(state_file, now_ms):
    try:
        with open(state_file, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return "no state for today", NO_STATE
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date().isoformat()
    if not isinstance(state, dict) or state.get("day") != today:
        return "no state for today", NO_STATE
    if state.get("stopped_since_ms"):
        return f"stopped since {clock_text(state['stopped_since_ms'])} (hard loss limit; quoting again at the next UTC day)", STOPPED
    if state.get("defensive_since_ms"):
        return f"defensive since {clock_text(state['defensive_since_ms'])} (loss limit passed; normal quoting at the next UTC day)", DEFENSIVE
    return "quoting normally", NORMAL
