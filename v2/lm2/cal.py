"""Trading calendars, release times and futures roll dates."""
from datetime import date, datetime, timedelta
from functools import lru_cache
import exchange_calendars as xc
from .util import UTC, local_to_utc

MONTH_CODE = dict(zip(range(1, 13), "FGHJKMNQUVXZ"))


@lru_cache(None)
def _cal(name):
    return xc.get_calendar(name, start="2003-01-02")


def fed_holidays(y):
    """Federal Reserve Bank holidays. A Sunday holiday moves to Monday. A Saturday holiday is not observed on Friday."""
    nth = lambda m, wd, n: date(y, m, 1) + timedelta((wd - date(y, m, 1).weekday()) % 7 + 7 * (n - 1))
    may = date(y, 5, 31); fixed = [date(y, 1, 1), date(y, 7, 4), date(y, 11, 11), date(y, 12, 25)] + ([date(y, 6, 19)] if y >= 2022 else [])
    return {nth(1, 0, 3), nth(2, 0, 3), may - timedelta(may.weekday()), nth(9, 0, 1), nth(10, 0, 2), nth(11, 3, 4)} | {d + timedelta(1) if d.weekday() == 6 else d for d in fixed}


def good_friday(y):
    a, b, c = y % 19, y // 100, y % 100; h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30; k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7; m = (a + 11 * h + 22 * k) // 451; n = h + k - 7 * m + 114
    return date(y, n // 31, n % 31 + 1) - timedelta(2)


GOOD_FRIDAY_OPEN = {2010, 2012, 2015, 2021, 2023, 2026}  # the jobs report fell on Good Friday and the bond market opened for a short day


def bond_holidays(y):
    """US bond-market full holidays (SIFMA convention): the Fed's, Good Friday in most years, and the Friday before a Saturday holiday except New Year."""
    sat = {d - timedelta(1) for d in (date(y, 7, 4), date(y, 11, 11), date(y, 12, 25), *([date(y, 6, 19)] if y >= 2022 else [])) if d.weekday() == 5}
    return fed_holidays(y) | sat | (set() if y in GOOD_FRIDAY_OPEN else {good_friday(y)})


@lru_cache(None)
def sessions(name="XNYS"):
    """ISO dates of every session. FED = Federal Reserve business days, BOND = US bond-market days, anything else is an exchange_calendars code."""
    if name in ("FED", "BOND"):
        end = date.fromisoformat(sessions("XNYS")[-1]); d, out = date(2003, 1, 2), []; f = fed_holidays if name == "FED" else bond_holidays
        hol = {h for y in range(2003, end.year + 1) for h in f(y)}
        while d <= end:
            if d.weekday() < 5 and d not in hol:
                out.append(d.isoformat())
            d += timedelta(1)
        return out
    return [d.strftime("%Y-%m-%d") for d in _cal(name).sessions]


@lru_cache(None)
def _index(name):
    return {d: i for i, d in enumerate(sessions(name))}


def is_session(d, name="XNYS"):
    return d in _index(name)


def shift(d, n, name="XNYS"):
    """n sessions after d. If d is not a session, counting starts from the previous one for n>0 and the next for n<0."""
    s, ix = sessions(name), _index(name)
    if d in ix:
        return s[ix[d] + n]
    import bisect
    k = bisect.bisect_left(s, d)
    return s[k + n - 1] if n > 0 else s[k + n] if n < 0 else s[k]


def on_or_after(d, name="XNYS"):
    return d if is_session(d, name) else shift(d, 1, name)


def on_or_before(d, name="XNYS"):
    return d if is_session(d, name) else shift(d, -1, name)


def session_close(d, name="XNYS"):
    return _cal(name).session_close(d).to_pydatetime().astimezone(UTC)


def session_open(d, name="XNYS"):
    return _cal(name).session_open(d).to_pydatetime().astimezone(UTC)


def is_early_close(d, name="XNYS"):
    return (session_close(d, name) - session_open(d, name)) < timedelta(hours=6.5)


def release_time(period, rule):
    """Modelled time at which an observation for `period` normally becomes public."""
    o = rule.get("overrides", {}).get(period)
    if o:
        return local_to_utc(o[:10], o[11:16], rule["tz"])
    c = rule.get("calendar", "XNYS")
    if rule["rule"] == "session_lag":
        d = period if rule["lag"] == 0 else shift(period, rule["lag"], c)
    elif rule["rule"] == "day_lag":
        d = on_or_after((date.fromisoformat(period) + timedelta(days=rule["lag"])).isoformat(), c)
    else:
        raise ValueError(rule["rule"])
    return local_to_utc(d, rule["time"], rule["tz"])


# ---- schedule slots -------------------------------------------------------
def slot_cutoff(slot, d):
    """UTC cutoff of a schedule slot on session d, or None when that market is closed."""
    if slot["calendar"] is None or not is_session(d, slot["calendar"]):
        return None
    if slot["time"].startswith("close+"):
        return session_close(d, slot["calendar"]) + timedelta(minutes=int(slot["time"][6:-1]))
    return local_to_utc(d, slot["time"], slot["tz"])


# ---- futures --------------------------------------------------------------
def third_friday(y, m):
    d = date(y, m, 1)
    return d + timedelta(days=(4 - d.weekday()) % 7 + 14)


def cl_expiry(y, m):
    """CL stops trading three business days before the 25th of the prior month (four if the 25th is not a business day)."""
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    t = date(py, pm, 25).isoformat()
    return shift(t, -3, "CMES") if is_session(t, "CMES") else shift(t, -4, "CMES")


def roll_date(spec, y, m):
    """First session on which the contract for (y, m) is no longer the active one."""
    r = spec["roll"]
    if r == "monday_before_third_friday":
        return on_or_after((third_friday(y, m) - timedelta(days=4)).isoformat(), "CMES")
    if r == "5_sessions_before_delivery_month":
        return shift(on_or_after(date(y, m, 1).isoformat(), "CMES"), -5, "CMES")
    if r == "5_sessions_before_cl_expiry":
        return shift(cl_expiry(y, m), -5, "CMES")
    raise ValueError(r)


def expiry(spec, y, m):
    if spec["roll"] == "monday_before_third_friday":
        return third_friday(y, m).isoformat()
    if spec["roll"] == "5_sessions_before_cl_expiry":
        return cl_expiry(y, m)
    return None  # exact last trading day is not modelled; the roll date is


def active_contract(root, spec, d):
    y, m = int(d[:4]), int(d[5:7])
    for k in range(0, 26):
        yy, mm = y + (m - 1 + k) // 12, (m - 1 + k) % 12 + 1
        if mm in spec["months"] and d < roll_date(spec, yy, mm):
            code = f"{root}{MONTH_CODE[mm]}{yy % 100:02d}"
            return {"root": root, "contract": code, "vendor_symbol": f"{code}.{spec['suffix']}", "exchange": spec["exchange"],
                    "contract_month": f"{yy}-{mm:02d}", "expiry": expiry(spec, yy, mm), "roll_date": roll_date(spec, yy, mm), "roll_rule": spec["roll"]}
    raise ValueError(d)
