"""Source adapters. Parsers are separate from transport so recorded payloads can be replayed.

Transports: http (urllib) and bundle (a JSON file of {key: {url, received_at, status, body}}), used when
the runner cannot reach a site and a browser captured the responses instead."""
import csv, io, json, math, urllib.parse, urllib.request
from .util import iso, now, parse_utc

UA = {"User-Agent": "Mozilla/5.0 (liquidity-monitor research; github.com/jehhyun/liquidity-monitor)"}
FD = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"


class Unavailable(Exception):
    pass


class Http:
    name = "http"

    def __init__(self):
        self.log = {}

    def get(self, key, url):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=12 if "yahoo.com" in url else 45) as r:
                body = r.read().decode("utf-8", "replace")
        except Exception as e:
            raise Unavailable(f"{key}: {type(e).__name__}: {str(e)[:120]}") from e
        t = iso(now())
        self.log[key] = {"url": url, "received_at": t, "status": 200, "body": body}
        return body, t


class Bundle:
    name = "browser_bundle"

    def __init__(self, path):
        self.log = json.load(open(path, encoding="utf-8"))

    def get(self, key, url):
        r = self.log.get(key)
        if not r or r.get("status") != 200:
            raise Unavailable(f"{key}: not in bundle or status {r and r.get('status')}")
        return r["body"], r["received_at"]


# ---- parsers -------------------------------------------------------------
def parse_fred_csv(body):
    rows = list(csv.reader(io.StringIO(body)))
    if not rows or len(rows[0]) < 2 or "date" not in rows[0][0].lower():
        raise Unavailable("unexpected FRED CSV header")
    return [(r[0], None if r[1] in ("", ".") else float(r[1])) for r in rows[1:] if len(r) >= 2]


def parse_alfred_json(body):
    """FRED API observations with realtime_start/realtime_end -> [(period, value, first_known_date)]."""
    return [(o["date"], None if o["value"] == "." else float(o["value"]), o["realtime_start"]) for o in json.loads(body)["observations"]]


def parse_yahoo_daily(body):
    r = json.loads(body)["chart"]["result"][0]
    from datetime import datetime, timezone
    q = r["indicators"]["quote"][0]["close"]
    return [(datetime.fromtimestamp(t, timezone.utc).date().isoformat(), round(v, 4)) for t, v in zip(r["timestamp"], q) if v is not None]


def parse_yahoo_quote(body, received_at):
    from datetime import datetime, timezone
    m = json.loads(body)["chart"]["result"][0]["meta"]
    return {"price": m["regularMarketPrice"], "traded_at": iso(datetime.fromtimestamp(m["regularMarketTime"], timezone.utc)), "received_at": received_at, "vendor": "yahoo"}


def parse_yahoo_bars(body):
    from datetime import datetime, timezone
    r = json.loads(body)["chart"]["result"][0]; q = r["indicators"]["quote"][0]
    return [(iso(datetime.fromtimestamp(t, timezone.utc)), o, lo) for t, o, lo in zip(r["timestamp"], q["open"], q.get("low") or q["open"]) if o is not None]


def parse_dts_tga(body):
    """Closing balance row. Since 2022 the amount sits in open_today_bal and close_today_bal is the text 'null'."""
    out = {}
    for r in json.loads(body)["data"]:
        if r["account_type"] == "Treasury General Account (TGA) Closing Balance":
            v = r["close_today_bal"] if r["close_today_bal"] not in (None, "null") else r["open_today_bal"]
            out[r["record_date"]] = float(v)
    return sorted(out.items())


def parse_nyfed_rp(body):
    out = {}
    for o in json.loads(body)["repo"]["operations"]:
        if o.get("operationType") == "Repo" and o.get("auctionStatus") == "Results":
            out[o["operationDate"]] = out.get(o["operationDate"], 0.0) + float(o.get("totalAmtAccepted") or 0)
    return sorted(out.items())


# ---- collection ----------------------------------------------------------
def collect(store, transport, origin="live", start="2023-12-20", futures_deadline=None):
    """Fetch every source independently. One failure never blocks another and never writes a value.

    Order: official macro series, Treasury ledgers, market indicators, futures. Futures come last and stop at
    futures_deadline, so a slow vendor cannot delay anything else. Returns (report, auxiliary payloads)."""
    from . import cal, providers
    from .util import config
    rep, aux = {}, {}
    today = now().date().isoformat()

    def do(key, group, fn):
        info = {"group": group}
        try:
            info["new"] = fn(info); info["status"] = "ok"
        except Unavailable as e:
            info.update(status="unavailable", error=str(e))
        except Exception as e:
            info.update(status="parse_error", error=f"{type(e).__name__}: {str(e)[:160]}")
        rep[key] = info

    def yahoo(sym, rng="3y"):
        return f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range={rng}&interval=1d"

    def one(sid, s, info):
        first = not store.rows(sid)
        org = "backfill" if first and origin == "live" else origin; src, src_id = s["source"], None
        if s["source"] == "fred":
            b, t = transport.get(sid, f"{s['url']}&cosd={start}"); pts = parse_fred_csv(b)
        elif s["source"] == "yahoo":
            try:
                b, t = transport.get(sid, yahoo(s["source_id"])); pts = parse_yahoo_daily(b)
                pts = [p for p in pts if parse_utc(t) >= cal.release_time(p[0], s["release"])]  # drop today's unfinished bar
            except Exception as e:
                fb = s.get("fallback")
                if not fb:
                    raise
                info["primary_error"] = f"{type(e).__name__}: {str(e)[:120]}"; src, src_id = fb["source"], fb["source_id"]
                b, t = transport.get(sid + "_FALLBACK", f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={src_id}&cosd={start}")
                have = {r["period"] for r in store.rows(sid) if r["value"] is not None}
                pts = [p for p in parse_fred_csv(b) if p[0] not in have]  # fills gaps only; never revises the primary source
                if not pts:
                    info["fallback"] = src_id; return 0
        elif s["source"] == "fiscaldata_dts":
            b, t = transport.get(sid, FD + "/v1/accounting/dts/operating_cash_balance?sort=-record_date&page[size]=400"); pts = parse_dts_tga(b)
        else:
            b, t = transport.get(sid, "https://markets.newyorkfed.org/api/rp/all/all/results/last/60.json"); pts = parse_nyfed_rp(b)
        pts = [p for p in pts if p[1] is not None and math.isfinite(p[1]) and p[0] >= start]
        if not pts:
            raise Unavailable(f"{sid}: empty response")
        if src_id:
            info["fallback"] = src_id
        n = store.add(sid, pts, t, org, transport.name, src, source_id=src_id); info["revised"] = store.last_revised
        return n

    def treasury(info):
        recs, ts = [], []
        for k, u in (("TREASURY_ANNOUNCED", "announced?format=json"), ("TREASURY_AUCTIONED", "auctioned?format=json&days=21")):
            b, t = transport.get(k, "https://www.treasurydirect.gov/TA_WS/securities/" + u); recs += json.loads(b); ts.append(t)
        keep = [r for r in recs if (r.get("issueDate") or "")[:10] >= cal.shift(today, -15)]
        merged = {}
        for r in keep:  # a completed auction record replaces its announcement but keeps the maturity fields
            k = (r["cusip"], r["issueDate"][:10]); merged[k] = {**merged.get(k, {}), **{a: v for a, v in r.items() if v not in ("", None)}}
        aux["treasury"] = {"records": list(merged.values()), "received_at": max(ts)}
        return len(merged)

    def mspd(info):
        b, t = transport.get("MSPD", FD + f"/v1/debt/mspd/mspd_table_3_market?sort=-record_date,maturity_date&page[size]=1000&filter=maturity_date:gte:{today},maturity_date:lte:{cal.shift(today, 21)}")
        rows = json.loads(b)["data"]; last = max(r["record_date"] for r in rows)
        aux["mspd"] = {"rows": [r for r in rows if r["record_date"] == last], "record_date": last, "received_at": t}
        return len(aux["mspd"]["rows"])

    market = lambda s: s["input_group"] in ("vix", "move")
    for sid, s in store.reg.items():
        if not market(s):
            do(sid, s["input_group"], lambda i, sid=sid, s=s: one(sid, s, i))
    do("TREASURY", "macro", treasury); do("MSPD", "macro", mspd)
    for sid, s in store.reg.items():
        if market(s):
            do(sid, s["input_group"], lambda i, sid=sid, s=s: one(sid, s, i))

    quotes, errors, prov, why = {}, {}, None, None
    prov, why = providers.attempt(providers.active)
    for root, spec in config("futures.json")["roots"].items():
        k = cal.active_contract(root, spec, today); q = None
        if prov is None:
            e = why
        elif futures_deadline and now() >= futures_deadline:
            e = "skipped_deadline: no time left before the cutoff"
        else:
            q, e = providers.attempt(prov.quote, transport, k)
        if q:
            quotes[k["vendor_symbol"]] = q
        else:
            errors[root] = e
            rep[f"FUTURES_{root}"] = {"group": "futures_prices", "status": "unavailable", "error": e}
    # always recorded, even when empty, so an outage can never fall back to an earlier run's quotes
    aux["futures_quotes"] = {"quotes": quotes, "errors": errors, "provider": prov.id if prov else None, "received_at": max([q["received_at"] for q in quotes.values()], default=iso(now()))}
    rep["FUTURES"] = {"group": "futures_prices", "status": "ok" if quotes else "unavailable", "new": len(quotes), **({"error": "no contract returned a usable quote"} if not quotes else {})}
    return rep, aux
