"""Measures the futures vendor from its own responses. Reports counts and times only, never prices."""
from datetime import timedelta
from . import cal, futures
from .util import iso, parse_utc


def bars_report(bars, received_at):
    """bars: [(start_utc, open, low)] for one contract."""
    if not bars:
        return {"sessions": 0}
    t = sorted(parse_utc(b[0]) for b in bars); have = set(t); a, b = iso(t[0])[:10], iso(t[-1])[:10]
    S = [d for d in cal.sessions() if a <= d <= b and futures.anchor_time(d) + timedelta(minutes=10) <= parse_utc(received_at) and futures.anchor_time(d) >= t[0]]; off, rth = {}, []
    for d in S:
        p = futures.pick_anchor([x for x in ((b[0], b[1]) for b in bars) if iso(x[0])[:10] == d], d); k = "none" if p is None else str(p["offset_seconds"]); off[k] = off.get(k, 0) + 1
        o, c = cal.session_open(d), cal.session_close(d); n = int((c - o).total_seconds() // 300); rth.append((sum(o + timedelta(minutes=5 * i) in have for i in range(n)), n))
    return {"first_bar": iso(t[0]), "last_bar": iso(t[-1]), "sessions": len(S), "opening_bar_offset_seconds": dict(sorted(off.items())), "exact_0930_sessions": off.get("0", 0), "usable_opening_sessions": len(S) - off.get("none", 0),
            "regular_hours_bars_present_pct": round(100 * sum(x for x, _ in rth) / max(1, sum(n for _, n in rth)), 2)}


def audit(provider, transport, today):
    """Active contract, the next one, and the one before, for ES and NQ."""
    from . import pilot, providers
    from .util import config
    out = {"provider": provider.id, "measured_on": today, "contracts": {}}
    for root in pilot.ROOTS:
        sp = config("futures.json")["roots"][root]; k = cal.active_contract(root, sp, today); n = cal.active_contract(root, sp, cal.on_or_after(k["roll_date"])); p = cal.active_contract(root, sp, (parse_utc(today + "T00:00:00Z") - timedelta(days=85)).date().isoformat())
        for role, c in (("active", k), ("next", n), ("previous", p)):
            if role == "previous" and p["contract"] == k["contract"]:
                continue
            r, e = providers.attempt(provider.bars, transport, c); q, _ = providers.attempt(provider.quote, transport, c)
            row = {"role": role, "error": e} if e else {"role": role, **bars_report(*r)}
            if q:
                row["last_trade_minutes_behind_market"] = futures.quote_status({"null_reason": None, "traded_at": q["traded_at"], "session_calendar": "CMES"}, q["received_at"])["minutes_behind_market"]
            out["contracts"][c["contract"]] = row
    return out
