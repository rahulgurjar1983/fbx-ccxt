import dataclasses
import tomllib
from dataclasses import dataclass

from ..client import check_base

LOOKUP_BOUND_MS = 2_500
CANCEL_AFTER_MIN_MS = 5_000
CANCEL_AFTER_MAX_MS = 600_000
MAX_LOTS_A_SIDE = 50
ENVIRONMENTS = ("certification", "local")
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USDT/book?level=1"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    base_url: str
    environment: str
    key_file: str
    state_file: str
    stop_file: str
    outside_url: str = COINBASE
    outside_ca: str = ""
    levels: int = 1
    lots: int = 50
    half_spread_bp: int = 50
    level_step_bp: int = 25
    requote_bp: int = 10
    min_requote_ms: int = 2_000
    phase_ms: int = 150
    divergence_stop_bp: int = 100
    divergence_resume_bp: int = 50
    outside_max_age_ms: int = 5_000
    inventory_limit_lots: int = 400
    max_open_orders: int = 4
    max_notional_usdt: int = 1_000
    loss_limit_usdt: int = 300
    timer_ms: int = 30_000
    rearm_every_ms: int = 10_000
    rearm_margin_ms: int = 10_000
    request_timeout_ms: int = 5_000
    rate_per_second: int = 4
    rate_burst: int = 4
    loop_ms: int = 1_000
    max_rate_strikes: int = 5
    max_unavailable_ms: int = 20_000
    settle_ms: int = 10_000


def validate(c):
    problems = []
    for f in dataclasses.fields(c):
        value = getattr(c, f.name)
        if f.type is int and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            problems.append(f"{f.name} must be a whole number, not {value!r}")
        if f.type is str and not isinstance(value, str):
            problems.append(f"{f.name} must be text, not {value!r}")
    if problems:
        raise ConfigError("; ".join(problems))
    rules = [
        (c.environment in ENVIRONMENTS, f"environment must be one of {ENVIRONMENTS}: the bot never runs in production"),
        (bool(c.key_file and c.state_file and c.stop_file), "key_file, state_file and stop_file must be set"),
        (1 <= c.levels <= 3 and c.lots >= 1, "levels must be 1 to 3 and lots at least 1"),
        (c.levels * c.lots <= MAX_LOTS_A_SIDE, f"levels x lots must be at most {MAX_LOTS_A_SIDE} a side (0.005 BTC, plan 1zl 6.3)"),
        (1 <= c.requote_bp < c.half_spread_bp <= 1_000, "requote_bp must be at least 1 and below half_spread_bp, which is at most 1000"),
        (c.divergence_resume_bp < c.divergence_stop_bp, "divergence_resume_bp must be below divergence_stop_bp"),
        (2 * c.levels <= c.max_open_orders <= 2 * c.levels + 2, "max_open_orders must be from 2 x levels to 2 x levels + 2"),
        (CANCEL_AFTER_MIN_MS <= c.timer_ms <= CANCEL_AFTER_MAX_MS, f"timer_ms must be {CANCEL_AFTER_MIN_MS} to {CANCEL_AFTER_MAX_MS}"),
        (c.rearm_margin_ms >= LOOKUP_BOUND_MS + c.request_timeout_ms, "rearm_margin_ms must cover the store's lookup bound plus a request timeout"),
        (c.rearm_every_ms + c.rearm_margin_ms + LOOKUP_BOUND_MS <= c.timer_ms, "timer_ms must exceed rearm_every_ms + rearm_margin_ms + 2500"),
        (1 <= c.rate_per_second <= 10 and 1 <= c.rate_burst <= 5, "rate_per_second must be 1 to 10 and rate_burst 1 to 5"),
        (c.loop_ms >= 500 and c.phase_ms < 500 and c.min_requote_ms >= c.loop_ms, "loop_ms at least 500, phase_ms under 500, min_requote_ms at least loop_ms"),
        (c.max_rate_strikes >= 1 and c.max_unavailable_ms < c.timer_ms, "max_rate_strikes at least 1 and max_unavailable_ms under timer_ms"),
        (c.outside_url.startswith("https://"), "outside_url must be https"),
    ]
    problems = [message for good, message in rules if not good]
    try:
        check_base(c.base_url)
    except ValueError as e:
        problems.append(str(e))
    if problems:
        raise ConfigError("; ".join(problems))
    return c


def load(path):
    try:
        with open(path, "rb") as f:
            values = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    known = {f.name for f in dataclasses.fields(Config)}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ConfigError(f"unknown settings: {unknown}")
    try:
        return validate(Config(**values))
    except TypeError as e:
        raise ConfigError(str(e)) from e
