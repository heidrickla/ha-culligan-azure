"""Derived health metrics for a Culligan softener.

The raw telemetry says nothing is wrong. The RELATIONSHIPS between datapoints
do -- a unit regenerating daily when its capacity implies weekly is burning
several times the salt and backwash water it should, and nothing in the app or
the API flags it.

Pure functions over a datapoints dict, so the maths is testable without Home
Assistant. Every derived value returns None when its inputs are missing or
nonsensical rather than guessing.

UNITS CAVEAT, stated plainly because it drives the headline metric:
`total_capacity` is assumed to be *gallons of treated water per regeneration
cycle*. That is consistent with the observed unit (total_capacity 1000,
average_daily_use 204, reserve_capacity_volume 500) but is NOT confirmed against
Culligan documentation. If it turns out to be grains, the expected-interval
figure scales but the "actual vs expected" comparison keeps its shape.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

# Regenerating more than this many times more often than capacity implies is
# treated as a fault worth surfacing. 2x is deliberately forgiving -- reserve
# capacity and safety margins legitimately pull the real interval below the
# theoretical one.
OVER_REGEN_RATIO = 0.5

# Most residential softeners are serviced annually.
SERVICE_INTERVAL_DAYS = 365


def as_number(dp: dict[str, Any], key: str) -> float | None:
    """Fetch a numeric datapoint, or None if absent/not a number.

    Shared with the entity platforms: raw truthiness on telemetry is a trap
    because values can arrive as strings and bool("0") is True.
    """
    v = dp.get(key)
    if isinstance(v, bool) or v is None:
        return None
    try:
        number = float(v) if isinstance(v, (int, float)) else float(str(v).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    # "nan" and "inf" parse as floats but are not readings.
    return number if math.isfinite(number) else None


def whole(value: float | None) -> int | float | None:
    """A whole number as an int, so a state reads "29", not "29.0", as the raw
    datapoint used to."""
    if value is not None and value.is_integer():
        return int(value)
    return value


# Bypass, measured on a GBX2 (firmware V2.61), 2026-12-07, by switching it from
# the Culligan app and reading the telemetry each time:
#
#                           valve_position_1  unit_status_tank_1  time_rem_in_position
#   in service                     0                  1                     0
#   permanent bypass               5                  6            4294967295
#   30-minute timed bypass         5                  6            29, then 27 ...
#
# actual_state_dealer_bypass stayed 0 in every state, so it does not show a bypass
# set from the app. It is still honoured when set, but its 0 proves nothing.
# A regeneration's valve position and unit status have not been captured, so
# when both are reported both must say bypass.
BYPASS_VALVE_POSITION = 5
BYPASS_UNIT_STATUS = 6
# time_rem_in_position while a bypass has no end: all 32 bits set.
NO_END = 0xFFFFFFFF
# The models the readings above were measured on. Every other model, the GBX1
# included, takes the GBX1 path below (bypassed_on, regen_minutes_on).
MEASURED_BYPASS_MODELS = frozenset({"gbx2"})


def bypass_measured(device: dict[str, Any]) -> bool:
    """True for a model whose bypass readings were measured.

    Read from the registry model ("gbx2"), or from the serial's prefix
    ("GBX2-...") when the model is missing.
    """
    model = str(device.get("model") or "").lower()
    prefix = str(device.get("serialNumber") or "").split("-", 1)[0].lower()
    return model in MEASURED_BYPASS_MODELS or prefix in MEASURED_BYPASS_MODELS


def is_bypassed(dp: dict[str, Any]) -> bool | None:
    """True while the valve is in bypass, timed or permanent.

    A set dealer flag is enough. Otherwise the valve position and unit status
    decide, and both must agree when both are reported. None when neither is
    reported, since a dealer flag of 0 does not rule a bypass out.
    """
    if as_number(dp, "actual_state_dealer_bypass"):
        return True
    position = as_number(dp, "valve_position_1")
    status = as_number(dp, "unit_status_tank_1")
    readings = [
        reading
        for reading in (
            None if position is None else position == BYPASS_VALVE_POSITION,
            None if status is None else status == BYPASS_UNIT_STATUS,
        )
        if reading is not None
    ]
    return all(readings) if readings else None


def bypass_mode(dp: dict[str, Any]) -> str | None:
    """ "timed" or "permanent" while bypassed, else None."""
    if not is_bypassed(dp):
        return None
    timer = as_number(dp, "time_rem_in_position")
    if timer is None:
        return None
    return "permanent" if timer == NO_END else "timed"


def bypass_minutes_remaining(dp: dict[str, Any]) -> float | None:
    """Minutes left of a timed bypass, or None when permanent or not bypassed."""
    if bypass_mode(dp) != "timed":
        return None
    return as_number(dp, "time_rem_in_position")


def regen_minutes_remaining(dp: dict[str, Any]) -> float | None:
    """Minutes left of a regeneration cycle, 0 when none is running.

    time_rem_in_position times whatever position the valve holds, so during a
    bypass it counts the bypass down, or reads NO_END, and says nothing about
    regeneration. A running timer on a unit whose bypass state is unknown could
    be either, so it is unknown too.
    """
    bypassed = is_bypassed(dp)
    if bypassed:
        return 0.0
    timer = as_number(dp, "time_rem_in_position")
    if timer is None:
        return None
    if timer == NO_END:
        return 0.0
    if timer > 0 and bypassed is None:
        return None
    return timer


# The GBX1 path. It is left in only in case a GBX1's protocol is actually
# different from a GBX2's: nobody has captured a bypass on a GBX1, and this
# integration was built against one reading the dealer flag. It reads the way
# the integration did before, and falls through to the GBX2 readings whenever
# those show a bypass the old reading missed, or the old reading has nothing.
# Once a bypass is measured on a GBX1, add it to MEASURED_BYPASS_MODELS if it
# reads like a GBX2, or give it its own codes, and delete this path.


def dealer_flag_bypassed(dp: dict[str, Any]) -> bool | None:
    """The bypass reading used before the GBX2 was measured. Unknown when the
    unit does not report the flag."""
    v = as_number(dp, "actual_state_dealer_bypass")
    return None if v is None else bool(v)


def bypassed_on(dp: dict[str, Any], measured: bool) -> bool | None:
    """True while the valve is in bypass, for a GBX2 or, on the GBX1 path, for
    any other model.

    On the GBX1 path the dealer flag decides first, as it did before. A bypass
    the GBX2 readings show counts even when the flag says 0, and the GBX2
    readings decide when the flag is not reported.
    """
    gbx2 = is_bypassed(dp)
    if measured:
        return gbx2
    flag = dealer_flag_bypassed(dp)
    if flag is True or gbx2 is True:
        return True
    return gbx2 if flag is None else flag


def regen_minutes_on(dp: dict[str, Any], measured: bool) -> float | None:
    """Minutes left of a regeneration cycle, for a GBX2 or, on the GBX1 path,
    for any other model.

    On the GBX1 path the raw position timer counts, as it did before, except
    while a bypass shows or the timer reads NO_END. Then it is timing the
    bypass, as on a GBX2, and no regeneration is running.
    """
    if measured:
        return regen_minutes_remaining(dp)
    timer = as_number(dp, "time_rem_in_position")
    if timer is None:
        return None
    if timer == NO_END or bypassed_on(dp, measured=False):
        return 0.0
    return timer


def regens_per_day(dp: dict[str, Any]) -> float | None:
    """Lifetime average regenerations per day."""
    total = as_number(dp, "total_regens_since_install")
    days = as_number(dp, "days_since_install")
    if total is None or days is None or days <= 0:
        return None
    return total / days


def recent_regens_per_day(dp: dict[str, Any]) -> float | None:
    """Regenerations per day over the trailing 14 days -- catches a unit that
    has recently started over-cycling, which the lifetime average would dilute."""
    recent = as_number(dp, "total_regens_last_14_days")
    if recent is None:
        return None
    return recent / 14.0


def actual_days_between_regens(dp: dict[str, Any]) -> float | None:
    """Observed interval, preferring recent behaviour over the lifetime average."""
    rate = recent_regens_per_day(dp)
    if rate is None or rate <= 0:
        rate = regens_per_day(dp)
    if rate is None or rate <= 0:
        return None
    return 1.0 / rate


def expected_days_between_regens(dp: dict[str, Any]) -> float | None:
    """How often the unit *should* regenerate, from capacity and usage.

    See the units caveat in the module docstring.
    """
    capacity = as_number(dp, "total_capacity")
    usage = as_number(dp, "average_daily_use")
    if capacity is None or usage is None or usage <= 0 or capacity <= 0:
        return None
    return capacity / usage


def regen_efficiency_ratio(dp: dict[str, Any]) -> float | None:
    """actual / expected interval.

    1.0  = regenerating exactly as often as capacity implies
    <1.0 = regenerating MORE often than needed (wasting salt and water)
    >1.0 = regenerating less often (may indicate hardness breakthrough)
    """
    actual = actual_days_between_regens(dp)
    expected = expected_days_between_regens(dp)
    if actual is None or expected is None or expected <= 0:
        return None
    return actual / expected


def is_over_regenerating(dp: dict[str, Any]) -> bool | None:
    """True when the unit cycles far more often than its capacity justifies."""
    ratio = regen_efficiency_ratio(dp)
    if ratio is None:
        return None
    return ratio < OVER_REGEN_RATIO


def excess_regens_per_year(dp: dict[str, Any]) -> float | None:
    """Regenerations per year beyond what capacity implies. This is the number
    that translates into wasted salt and water."""
    actual = actual_days_between_regens(dp)
    expected = expected_days_between_regens(dp)
    if actual is None or expected is None or actual <= 0 or expected <= 0:
        return None
    excess = (365.0 / actual) - (365.0 / expected)
    return max(0.0, excess)


def error_count(dp: dict[str, Any]) -> int | None:
    """Number of entries in the on-device fault log."""
    errors = dp.get("errors")
    if not isinstance(errors, list):
        return None
    return len(errors)


def last_error(dp: dict[str, Any]) -> dict[str, Any] | None:
    """Most recent fault-log entry, by date. Dates are device-clock stamped, so
    they are only as trustworthy as the controller clock was at the time."""
    errors = dp.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    dated = [e for e in errors if isinstance(e, dict) and e.get("date")]
    if not dated:
        return None
    return max(dated, key=lambda e: str(e.get("date")))


def most_common_error(dp: dict[str, Any]) -> tuple[int, int] | None:
    """(error_number, occurrences) for the most frequent fault.

    A code that repeats is a pattern; a one-off usually is not.
    """
    errors = dp.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    counts: Counter[int] = Counter(
        e["num"]
        for e in errors
        if isinstance(e, dict) and isinstance(e.get("num"), int)
    )
    if not counts:
        return None
    return counts.most_common(1)[0]


def service_overdue(dp: dict[str, Any]) -> bool | None:
    days = as_number(dp, "days_since_last_service")
    if days is None:
        return None
    return days > SERVICE_INTERVAL_DAYS


def clock_is_wrong(dp: dict[str, Any], now_year: int) -> bool | None:
    """True if the controller clock is implausibly far off.

    The controller keeps its own clock, separate from the wifi module's
    NTP-synced one, and nothing syncs it -- so it can sit years behind without
    any alert. Detected by comparing the last power-up stamp against reality.
    """
    stamp = dp.get("last_power_up_time")
    if not isinstance(stamp, str) or len(stamp) < 4:
        return None
    try:
        year = int(stamp[:4])
    except ValueError:
        return None
    if year < 2000:  # zero/sentinel value, not a real reading
        return None
    # The stamp records a PAST event, so the two directions mean different
    # things. A future year is always a wrong clock. A past year needs slack:
    # one day of uptime across New Year puts last power-up in the prior
    # calendar year on a perfect clock.
    if year > now_year:
        return True
    return now_year - year >= 2


def summary(dp: dict[str, Any], now_year: int | None = None) -> dict[str, Any]:
    """All derived metrics in one dict, for diagnostics and attributes."""
    common = most_common_error(dp)
    return {
        "regens_per_day": regens_per_day(dp),
        "recent_regens_per_day": recent_regens_per_day(dp),
        "actual_days_between_regens": actual_days_between_regens(dp),
        "expected_days_between_regens": expected_days_between_regens(dp),
        "regen_efficiency_ratio": regen_efficiency_ratio(dp),
        "over_regenerating": is_over_regenerating(dp),
        "excess_regens_per_year": excess_regens_per_year(dp),
        "error_count": error_count(dp),
        "last_error": last_error(dp),
        "most_common_error_code": common[0] if common else None,
        "most_common_error_count": common[1] if common else None,
        "service_overdue": service_overdue(dp),
        "clock_is_wrong": clock_is_wrong(dp, now_year) if now_year else None,
    }
