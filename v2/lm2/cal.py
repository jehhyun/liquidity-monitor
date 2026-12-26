"""Trading calendars, release times and futures roll dates."""
from datetime import date, datetime, timedelta
from functools import lru_cache
import exchange_calendars as xc
from .util import UTC, local_to_utc

MONTH_CODE = dict(zip(range(1, 13), "FGHJKMNQUVXZ"))


@lru_cache(None)
def _cal(name):
    return xc.get_calendar(name, start="2003-01-02")


@lru_cache(None)
def sessions(name="XNYS"):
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
    if rule["rule"] == "session_lag":
        d = period if rule["lag"] == 0 else shift(period, rule["lag"])
    elif rule["rule"] == "day_lag":
        d = on_or_after((date.fromisoformat(period) + timedelta(days=rule["lag"])).isoformat())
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
