"""Futures observations, session anchors and roll-safe returns."""
import math
from datetime import timedelta
from . import cal
from .util import config, iso, local_to_utc, parse_utc, rnd


def observe(quotes, cutoff):
    """quotes: vendor_symbol -> {price, traded_at, received_at, vendor}. One row per configured root.

    A quote this run did not collect itself is reported as not collected. An earlier run's price is never carried forward."""
    cfg = config("futures.json"); c = parse_utc(cutoff); d = c.date().isoformat(); out = []; oldest = c - timedelta(minutes=cfg["quality"]["max_receipt_age_minutes"])
    for root, spec in cfg["roots"].items():
        k = cal.active_contract(root, spec, d); q = quotes.get(k["vendor_symbol"])
        base = dict(k, role=spec["role"], session_calendar=spec["session_calendar"], source=cfg["providers"].get(cfg["provider"], {}).get("label", cfg["provider"]), delay_status="delayed_assumed_10m", redistribution=cfg["redistribution"])
        none = lambda why: dict(base, price=None, price_type=None, traded_at=None, received_at=None, quote_age_seconds=None, null_reason=why)
        if not q or parse_utc(q["received_at"]) < oldest:
            out.append(none("not_collected"))
        elif not isinstance(q["price"], (int, float)) or not math.isfinite(q["price"]) or q["price"] <= 0:
            out.append(none("invalid_quote"))
        elif parse_utc(q["received_at"]) > c or parse_utc(q["traded_at"]) > c:
            out.append(none("received_after_cutoff"))
        else:
            out.append(dict(base, price=q["price"], price_type="last_trade", traded_at=iso(q["traded_at"]), received_at=iso(q["received_at"]),
                            quote_age_seconds=int((c - parse_utc(q["traded_at"])).total_seconds()), null_reason=None))
    return out


def last_open_minute(cutoff, name="CMES"):
    """The cutoff itself if the market was open then, otherwise the most recent close before it."""
    c = parse_utc(cutoff); d = (c + timedelta(days=1)).date().isoformat(); d = cal.on_or_before(d, name)
    for _ in range(8):
        if cal.session_open(d, name) <= c:
            return min(c, cal.session_close(d, name))
        d = cal.shift(d, -1, name)
    raise ValueError("no session found")


def quote_status(row, cutoff):
    """available | stale | missing, and the trade's age in open-market terms."""
    if row["null_reason"]:
        return {"status": "missing", "reason": row["null_reason"], "minutes_behind_market": None}
    m = max(0, (last_open_minute(cutoff, row["session_calendar"]) - parse_utc(row["traded_at"])).total_seconds() / 60)
    return {"status": "stale" if m > config("futures.json")["quality"]["stale_after_minutes"] else "available", "reason": None, "minutes_behind_market": rnd(m, 1)}


def anchor_time(d):
    return local_to_utc(d, "09:30", "America/New_York")


def pick_anchor(bars, d, tolerance_minutes=10):
    """bars: [(utc_iso, open_price)]. First bar opening at or after 09:30 ET within tolerance."""
    a = anchor_time(d); lim = a + timedelta(minutes=tolerance_minutes)
    for t, p in sorted(bars):
        u = parse_utc(t)
        if a <= u <= lim and p is not None and p > 0:
            return {"date": d, "at": iso(u), "price": p, "intended_at": iso(a), "offset_seconds": int((u - a).total_seconds())}
    return None


def realized_vol(root, start_session, anchors, horizon=5, detail=False):
    """anchors: (contract, session) -> price. Returns (value, reason). The window is fixed before looking at data.

    Each return uses one contract at both ends: the one active at the start of the segment, or, only if that one lacks a
    price at either end, the next contract. Two different contracts are never compared."""
    spec = config("futures.json")["roots"][root]
    days = [start_session] + [cal.shift(start_session, i) for i in range(1, horizon + 1)]
    s, used, why = 0.0, [], None
    for a, b in zip(days, days[1:]):
        first = cal.active_contract(root, spec, a); nxt = cal.active_contract(root, spec, cal.on_or_after(first["roll_date"]))
        k = next((c["contract"] for c in (first, nxt) if anchors.get((c["contract"], a)) is not None and anchors.get((c["contract"], b)) is not None), None)
        if k is None:
            c = first["contract"]; why = f"missing_anchor:{c}:{a if anchors.get((c, a)) is None else b}"; break
        s += math.log(anchors[(k, b)] / anchors[(k, a)]) ** 2; used.append(k)
    v = None if why else math.sqrt(s)
    return (v, why, used) if detail else (v, why)
