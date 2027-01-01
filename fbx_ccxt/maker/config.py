import dataclasses
import tomllib
from dataclasses import dataclass

from ..client import check_base
from .quotes import Level

LOOKUP_BOUND_MS = 2_500
CANCEL_AFTER_MIN_MS = 5_000
CANCEL_AFTER_MAX_MS = 600_000
MAX_LOTS_A_SIDE = 50
MAX_LADDER_LOTS_A_SIDE = 200
MAX_PLACES_A_DAY = 1_900
DEAD_MEN = ("exchange", "host")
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
    hard_loss_multiple: int = 3
    defensive_lots: int = 1
    defensive_spread_multiple: int = 2
    defensive_far_spread_multiple: int = 4
    defensive_far_extra_lots: int = 10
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
    offsets_bp: tuple = ()
    sizes_lots: tuple = ()
    near_bp: tuple = ()
    far_bp: tuple = ()
    skew_bp: int = 0
    refill_pct: int = 100
    place_budget_day: int = 1_600
    place_budget_burst: int = 200
    place_hold_ms: int = 30_000
    jump_bp: int = 0
    jump_window_ms: int = 60_000
    jump_pause_ms: int = 120_000
    cross_url: str = ""
    cross_apart_bp: int = 50
    cross_every_ms: int = 5_000
    cross_max_age_ms: int = 15_000
    inventory_quotes: bool = False
    risk_gamma: int = 20
    risk_kappa: int = 1_000
    spread_floor_bp: int = 12
    hourly_balance_bp: int = 200
    fill_step_bp: int = 5
    reserve_places: int = 200
    faucet: bool = False
    state_every_ms: int = 3_600_000
    dead_man: str = "exchange"
    dead_man_exception: str = ""
    host_max_unavailable_ms: int = 300_000

    def operator_profile(self):
        return self.inventory_quotes or bool(self.offsets_bp)

    def table(self):
        if self.offsets_bp:
            return [Level(*row) for row in zip(self.offsets_bp, self.sizes_lots, self.near_bp, self.far_bp)]
        offsets = [self.half_spread_bp + i * self.level_step_bp for i in range(self.levels)]
        return [Level(o, self.lots, o - self.requote_bp, o + self.requote_bp) for o in offsets]


def ladder_rules(c):
    rows = (c.offsets_bp, c.sizes_lots, c.near_bp, c.far_bp)
    if not c.offsets_bp:
        return [(not any(rows), "sizes_lots, near_bp and far_bp need offsets_bp")]
    whole = all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for row in rows for n in row)
    if not whole or len({len(row) for row in rows}) != 1 or len(c.offsets_bp) != c.levels:
        return [(False, "offsets_bp, sizes_lots, near_bp and far_bp must each hold one whole number of at least 1 a level")]
    return [
        (all(near < offset < far for offset, near, far in zip(c.offsets_bp, c.near_bp, c.far_bp)), "each level needs near_bp below its offset and far_bp above it"),
        (list(c.offsets_bp) == sorted(set(c.offsets_bp)) and c.offsets_bp[-1] <= 1_000, "offsets_bp must rise and end at most at 1000"),
        (sum(c.sizes_lots) <= MAX_LADDER_LOTS_A_SIDE, f"sizes_lots must add up to at most {MAX_LADDER_LOTS_A_SIDE} a side"),
        (1 <= c.jump_bp <= 5_000 and c.jump_window_ms >= 1_000, "offsets_bp needs jump_bp, 1 to 5000, and a jump_window_ms of at least 1000"),
        (c.cross_url.startswith("https://"), "offsets_bp needs cross_url, https"),
    ]


def validate(c):
    problems = []
    for f in dataclasses.fields(c):
        value = getattr(c, f.name)
        if f.type is int and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            problems.append(f"{f.name} must be a whole number, not {value!r}")
        if f.type is bool and not isinstance(value, bool):
            problems.append(f"{f.name} must be true or false, not {value!r}")
        if f.type is tuple and not isinstance(value, tuple):
            problems.append(f"{f.name} must be a list, not {value!r}")
        if f.type is str and not isinstance(value, str):
            problems.append(f"{f.name} must be text, not {value!r}")
    if problems:
        raise ConfigError("; ".join(problems))
    rules = [
        (c.environment in ENVIRONMENTS, f"environment must be one of {ENVIRONMENTS}: the bot never runs in production"),
        (bool(c.key_file and c.state_file and c.stop_file), "key_file, state_file and stop_file must be set"),
        (1 <= c.levels <= 3 and c.lots >= 1, "levels must be 1 to 3 and lots at least 1"),
        (bool(c.offsets_bp) or c.levels * c.lots <= MAX_LOTS_A_SIDE, f"levels x lots must be at most {MAX_LOTS_A_SIDE} a side (0.005 BTC, plan 1zl 6.3)"),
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
        (c.place_budget_burst >= 2 * c.levels and c.place_budget_day >= 1 and c.place_budget_day + c.place_budget_burst <= MAX_PLACES_A_DAY,
         f"place_budget_burst must cover every quote, and with place_budget_day be at most {MAX_PLACES_A_DAY}"),
        (1 <= c.refill_pct <= 100, "refill_pct must be 1 to 100"),
        (c.inventory_limit_lots >= 1, "inventory_limit_lots must be at least 1"),
        (1 <= c.hard_loss_multiple <= 20, "hard_loss_multiple must be 1 to 20: the hard stop is never removed or set under the soft limit"),
        (c.defensive_spread_multiple <= c.defensive_far_spread_multiple <= 20 and 0 <= c.defensive_far_extra_lots <= 50,
         "defensive_far_spread_multiple must be defensive_spread_multiple to 20 and defensive_far_extra_lots 0 to 50"),
        (1 <= c.defensive_lots <= 6 and 1 <= c.defensive_spread_multiple <= 10, "defensive_lots must be 1 to 6 and defensive_spread_multiple 1 to 10"),
        (c.dead_man in DEAD_MEN, f"dead_man must be one of {DEAD_MEN}"),
        (c.dead_man != "host" or bool(c.dead_man_exception.strip()), "dead_man = host needs dead_man_exception: who accepted running without the exchange's timer, and when"),
        (c.host_max_unavailable_ms <= 600_000, "host_max_unavailable_ms must be at most 600000"),
        (not c.operator_profile() or (1 <= c.jump_bp <= 5_000 and c.jump_window_ms >= 1_000 and c.cross_url.startswith("https://")),
         "inventory quoting needs jump protection and an HTTPS cross-check"),
        (1 <= c.risk_gamma <= 1_000 and 1 <= c.risk_kappa <= 100_000, "risk_gamma and risk_kappa must be positive and bounded"),
        (4 <= c.spread_floor_bp <= 1_000 and 1 <= c.fill_step_bp <= 1_000, "spread_floor_bp must exceed 3 and fill_step_bp must be positive, both at most 1000"),
        (1 <= c.hourly_balance_bp <= 200, "hourly_balance_bp must be between 1 and 200"),
        (not c.operator_profile() or (1 <= c.reserve_places and c.place_budget_day + c.reserve_places <= MAX_PLACES_A_DAY),
         f"reserve_places must be positive, and with place_budget_day be at most {MAX_PLACES_A_DAY}"),
        *ladder_rules(c),
    ]
    problems = [message for good, message in rules if not good]
    try:
        check_base(c.base_url)
    except ValueError as e:
        problems.append(str(e))
    if problems:
        raise ConfigError("; ".join(problems))
    return c


def read_toml(path):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e


def sweep_settings(path):
    values = read_toml(path)
    base_url, key_file = values.get("base_url"), values.get("key_file")
    if not isinstance(base_url, str) or not isinstance(key_file, str):
        raise ConfigError("base_url and key_file must be set")
    try:
        return check_base(base_url), key_file
    except ValueError as e:
        raise ConfigError(str(e)) from e


def load(path):
    values = read_toml(path)
    known = {f.name for f in dataclasses.fields(Config)}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ConfigError(f"unknown settings: {unknown}")
    try:
        return validate(Config(**{k: tuple(v) if isinstance(v, list) else v for k, v in values.items()}))
    except TypeError as e:
        raise ConfigError(str(e)) from e
