"""Source adapters. Parsers are separate from transport so recorded payloads can be replayed.

Transports: http (urllib) and bundle (a JSON file of {key: {url, received_at, status, body}}), used when
the runner cannot reach a site and a browser captured the responses instead."""
import csv, io, json, urllib.parse, urllib.request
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
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=45) as r:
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
def collect(store, transport, origin="live", start="2023-12-20"):
    """Fetch every source independently. One failure never blocks another and never writes a value."""
    from . import cal
    from .util import config
    rep, aux = {}, {}
    today = now().date().isoformat()

    def do(key, fn):
        try:
            rep[key] = {"status": "ok", "new": fn()}
        except Unavailable as e:
            rep[key] = {"status": "unavailable", "error": str(e)}
        except Exception as e:
            rep[key] = {"status": "parse_error", "error": f"{type(e).__name__}: {str(e)[:160]}"}

    def yahoo(sym, rng="3y"):
        return f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range={rng}&interval=1d"

    for sid, s in store.reg.items():
        def one(sid=sid, s=s):
            first = not store.rows(sid)
            org = "backfill" if first and origin == "live" else origin
            if s["source"] == "fred":
                b, t = transport.get(sid, f"{s['url']}&cosd={start}"); pts = parse_fred_csv(b); src = "fred"
            elif s["source"] == "yahoo":
                try:
                    b, t = transport.get(sid, yahoo(s["source_id"])); pts = parse_yahoo_daily(b); src = "yahoo"
                    pts = [p for p in pts if parse_utc(t) >= cal.release_time(p[0], s["release"])]  # drop today's unfinished bar
                except Unavailable:
                    fb = s.get("fallback")
                    if not fb:
                        raise
                    b, t = transport.get(sid + "_FALLBACK", f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fb['source_id']}&cosd={start}"); pts = parse_fred_csv(b); src = "fred"
            elif s["source"] == "fiscaldata_dts":
                b, t = transport.get(sid, FD + "/v1/accounting/dts/operating_cash_balance?sort=-record_date&page[size]=400"); pts = parse_dts_tga(b); src = s["source"]
            else:
                b, t = transport.get(sid, "https://markets.newyorkfed.org/api/rp/all/all/results/last/60.json"); pts = parse_nyfed_rp(b); src = s["source"]
            pts = [p for p in pts if p[1] is not None and p[0] >= start]
            if not pts:
                raise Unavailable(f"{sid}: empty response")
            return store.add(sid, pts, t, org, transport.name, src)
        do(sid, one)

    def treasury():
        recs, ts = [], []
        for k, u in (("TREASURY_ANNOUNCED", "announced?format=json"), ("TREASURY_AUCTIONED", "auctioned?format=json&days=21")):
            b, t = transport.get(k, "https://www.treasurydirect.gov/TA_WS/securities/" + u); recs += json.loads(b); ts.append(t)
        keep = [r for r in recs if (r.get("issueDate") or "")[:10] >= cal.shift(today, -15)]
        merged = {}
        for r in keep:  # a completed auction record replaces its announcement but keeps the maturity fields
            k = (r["cusip"], r["issueDate"][:10]); merged[k] = {**merged.get(k, {}), **{a: v for a, v in r.items() if v not in ("", None)}}
        aux["treasury"] = {"records": list(merged.values()), "received_at": max(ts)}
        return len(merged)
    do("TREASURY", treasury)

    def mspd():
        b, t = transport.get("MSPD", FD + f"/v1/debt/mspd/mspd_table_3_market?sort=-record_date,maturity_date&page[size]=1000&filter=maturity_date:gte:{today},maturity_date:lte:{cal.shift(today, 21)}")
        rows = json.loads(b)["data"]; last = max(r["record_date"] for r in rows)
        aux["mspd"] = {"rows": [r for r in rows if r["record_date"] == last], "record_date": last, "received_at": t}
        return len(aux["mspd"]["rows"])
    do("MSPD", mspd)

    def futs():
        q, ts, bad = {}, [], []
        for root, spec in config("futures.json")["roots"].items():
            v = cal.active_contract(root, spec, today)["vendor_symbol"]
            try:
                b, t = transport.get("FUT_" + v, f"https://query1.finance.yahoo.com/v8/finance/chart/{v}?range=1d&interval=5m"); q[v] = parse_yahoo_quote(b, t); ts.append(t)
            except Unavailable as e:
                bad.append(str(e))
        if not q:
            raise Unavailable("; ".join(bad)[:200])
        aux["futures_quotes"] = {"quotes": q, "received_at": max(ts)}
        return len(q)
    do("FUTURES", futs)
    return rep, aux
