"""Interchangeable futures price providers.

A provider turns one configured contract into a latest trade and a list of intraday bars. Nothing else in LM2 knows
which vendor is behind it. To add one: write a class with the same two methods, register it in PROVIDERS, describe it in
config/futures.json under "providers", and set "provider". An experiment names the provider it was registered with;
its forecasts are null under any other one, so two data sources can never be mixed inside one experiment."""
import json, math
from .sources import Unavailable, parse_yahoo_bars, parse_yahoo_quote
from .util import config, parse_utc


def clean_quote(q):
    """Refuse a price that is not a positive finite number, or one without a usable trade time."""
    p = q.get("price")
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0:
        raise Unavailable("invalid_quote: price is not a positive finite number")
    parse_utc(q["traded_at"])
    return q


class Yahoo:
    id = "yahoo"
    BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"

    def quote(self, transport, contract):
        s = contract["vendor_symbol"]; b, t = transport.get("FUT_" + s, f"{self.BASE}{s}?range=1d&interval=5m")
        return clean_quote(parse_yahoo_quote(b, t))

    def bars(self, transport, contract):
        """-> ([(bar_open_utc, open_price, low)], received_at). Bars without a positive finite open are dropped, never filled."""
        s = contract["vendor_symbol"]; b, t = transport.get("BARS_" + s, f"{self.BASE}{s}?range=60d&interval=5m")
        return [x for x in parse_yahoo_bars(b) if isinstance(x[1], (int, float)) and math.isfinite(x[1]) and x[1] > 0], t


class Off:
    """No futures prices are collected. Macro publication is unaffected."""
    id = "none"

    def quote(self, transport, contract):
        raise Unavailable("no futures provider configured")

    bars = quote


PROVIDERS = {p.id: p for p in (Yahoo, Off)}


def active():
    k = config("futures.json")["provider"]
    if k not in PROVIDERS:
        raise Unavailable(f"unknown futures provider {k!r}")
    return PROVIDERS[k]()


def attempt(fn, *a):
    """(result, None) or (None, short machine-readable reason). Any provider fault stays inside the futures stage."""
    try:
        return fn(*a), None
    except Unavailable as e:
        return None, "unavailable: " + str(e)[:140]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, OverflowError) as e:
        return None, f"malformed_response: {type(e).__name__}"
