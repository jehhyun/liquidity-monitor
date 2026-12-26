"""Futures observations, session anchors and roll-safe returns."""
import math
from datetime import timedelta
from . import cal
from .util import config, iso, local_to_utc, parse_utc, rnd


def observe(quotes, cutoff):
    """quotes: vendor_symbol -> {price, traded_at, received_at, vendor}. One row per configured root."""
    cfg = config("futures.json"); c = parse_utc(cutoff); d = c.date().isoformat(); out = []
    for root, spec in cfg["roots"].items():
        k = cal.active_contract(root, spec, d); q = quotes.get(k["vendor_symbol"])
        base = dict(k, role=spec["role"], session_calendar=spec["session_calendar"], source=cfg["vendor"], delay_status="delayed_assumed_10m", redistribution=cfg["redistribution"])
        if not q:
            out.append(dict(base, price=None, price_type=None, traded_at=None, received_at=None, quote_age_seconds=None, null_reason="not_collected"))
        elif parse_utc(q["received_at"]) > c or parse_utc(q["traded_at"]) > c:
            out.append(dict(base, price=None, price_type=None, traded_at=None, received_at=None, quote_age_seconds=None, null_reason="received_after_cutoff"))
        else:
            out.append(dict(base, price=q["price"], price_type="last_trade", traded_at=iso(q["traded_at"]), received_at=iso(q["received_at"]),
                            quote_age_seconds=int((c - parse_utc(q["traded_at"])).total_seconds()), null_reason=None))
    return out


def anchor_time(d):
    return local_to_utc(d, "09:30", "America/New_York")


def pick_anchor(bars, d, tolerance_minutes=10):
    """bars: [(utc_iso, open_price)]. First bar opening at or after 09:30 ET within tolerance."""
    a = anchor_time(d); lim = a + timedelta(minutes=tolerance_minutes)
    for t, p in sorted(bars):
        u = parse_utc(t)
        if a <= u <= lim and p is not None and p > 0:
            return {"date": d, "at": iso(u), "price": p}
    return None


def realized_vol(root, start_session, anchors, horizon=5):
    """anchors: (contract, session) -> price. Returns (value, reason). The window is fixed before looking at data."""
    spec = config("futures.json")["roots"][root]
    days = [start_session] + [cal.shift(start_session, i) for i in range(1, horizon + 1)]
    s = 0.0
    for a, b in zip(days, days[1:]):
        k = cal.active_contract(root, spec, a)["contract"]  # both ends use the contract active at the start
        p, q = anchors.get((k, a)), anchors.get((k, b))
        if p is None or q is None:
            return None, f"missing_anchor:{k}:{a if p is None else b}"
        s += math.log(q / p) ** 2
    return math.sqrt(s), None
