"""
Deterministic NYSE trading calendar & session classifier (America/New_York).

Covers all official NYSE full holidays (with weekend observance rules and
Gregorian Good Friday) and 13:00 ET early-close sessions.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")

REGULAR_OPEN_TIME = time(9, 30)
REGULAR_CLOSE_TIME = time(16, 0)
EARLY_CLOSE_TIME = time(13, 0)
PREMARKET_OPEN_TIME = time(4, 0)
AFTERHOURS_CLOSE_TIME = time(20, 0)
EARLY_AFTERHOURS_CLOSE_TIME = time(17, 0)


def _easter_sunday(year: int) -> date:
    """Meeus/Jones/Butcher Gregorian Easter algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-based) occurrence of weekday (0=Mon..6=Sun) in month."""
    d = date(year, month, 1)
    offset = (weekday - d.weekday()) % 7
    return d + timedelta(days=offset + 7 * (n - 1))


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _observe_fixed_holiday(d: date) -> date:
    """NYSE observance: Saturday -> preceding Friday, Sunday -> following Monday."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def _nyse_holidays_for_year(year: int) -> dict[date, str]:
    holidays: dict[date, str] = {}

    # New Year's Day (Jan 1; note if Jan 1 is Saturday it is observed Fri Dec 31 of prior year,
    # and Jan 1 of year+1 may be observed Dec 31 of this year).
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "New Year's Day (Observed)"
    elif nyd.weekday() < 5:
        holidays[nyd] = "New Year's Day"

    next_nyd = date(year + 1, 1, 1)
    if next_nyd.weekday() == 5:
        holidays[date(year, 12, 31)] = "New Year's Day (Observed)"

    # MLK Day — 3rd Monday of January
    holidays[_nth_weekday_of_month(year, 1, 0, 3)] = "Martin Luther King, Jr. Day"

    # Presidents' Day — 3rd Monday of February
    holidays[_nth_weekday_of_month(year, 2, 0, 3)] = "Presidents' Day"

    # Good Friday — Friday before Easter Sunday
    holidays[_easter_sunday(year) - timedelta(days=2)] = "Good Friday"

    # Memorial Day — Last Monday of May
    holidays[_last_weekday_of_month(year, 5, 0)] = "Memorial Day"

    # Juneteenth — June 19 (observed since 2022)
    if year >= 2022:
        holidays[_observe_fixed_holiday(date(year, 6, 19))] = "Juneteenth National Independence Day"

    # Independence Day — July 4
    holidays[_observe_fixed_holiday(date(year, 7, 4))] = "Independence Day"

    # Labor Day — 1st Monday of September
    holidays[_nth_weekday_of_month(year, 9, 0, 1)] = "Labor Day"

    # Thanksgiving Day — 4th Thursday of November
    thanksgiving = _nth_weekday_of_month(year, 11, 3, 4)
    holidays[thanksgiving] = "Thanksgiving Day"

    # Christmas Day — December 25
    holidays[_observe_fixed_holiday(date(year, 12, 25))] = "Christmas Day"

    return holidays


def is_nyse_holiday(d: date) -> tuple[bool, Optional[str]]:
    name = _nyse_holidays_for_year(d.year).get(d)
    return (name is not None, name)


def is_nyse_early_close(d: date) -> tuple[bool, Optional[str]]:
    if d.weekday() >= 5:
        return (False, None)
    is_hol, _ = is_nyse_holiday(d)
    if is_hol:
        return (False, None)

    # Day after Thanksgiving (Black Friday)
    thanksgiving = _nth_weekday_of_month(d.year, 11, 3, 4)
    if d == thanksgiving + timedelta(days=1):
        return (True, "Day after Thanksgiving (13:00 ET Early Close)")

    # Christmas Eve (when Mon–Thu)
    if d.month == 12 and d.day == 24 and d.weekday() in (0, 1, 2, 3):
        return (True, "Christmas Eve (13:00 ET Early Close)")

    # July 3 (when Mon–Thu, i.e., July 4 is Tue–Fri)
    if d.month == 7 and d.day == 3 and d.weekday() in (0, 1, 2, 3):
        return (True, "Day before Independence Day (13:00 ET Early Close)")

    return (False, None)


def classify_us_equity_session(dt: datetime) -> dict[str, Any]:
    """Classify a timestamp into NYSE session state using America/New_York rules."""
    aware_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    et = aware_utc.astimezone(NY_TZ)
    d = et.date()
    t = et.time()

    is_hol, hol_name = is_nyse_holiday(d)
    early_close, early_reason = is_nyse_early_close(d)

    if d.weekday() >= 5:
        state = "WEEKEND_CLOSED"
        is_regular = False
    elif is_hol:
        state = "NYSE_HOLIDAY_CLOSED"
        is_regular = False
    else:
        close_t = EARLY_CLOSE_TIME if early_close else REGULAR_CLOSE_TIME
        ah_close_t = EARLY_AFTERHOURS_CLOSE_TIME if early_close else AFTERHOURS_CLOSE_TIME
        if REGULAR_OPEN_TIME <= t < close_t:
            state = "REGULAR_OPEN"
            is_regular = True
        elif (PREMARKET_OPEN_TIME <= t < REGULAR_OPEN_TIME) or (close_t <= t < ah_close_t):
            state = "EXTENDED_HOURS"
            is_regular = False
        else:
            state = "OVERNIGHT_CLOSED"
            is_regular = False

    return {
        "session_state": state,
        "is_regular_open": is_regular,
        "is_early_close": early_close,
        "early_close_reason": early_reason,
        "holiday_name": hol_name,
        "et_timestamp": et.isoformat(),
    }
