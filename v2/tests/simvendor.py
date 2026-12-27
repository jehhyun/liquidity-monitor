"""A simulated outside world for tests: clock, sources and futures vendor. All values are synthetic.

The futures side copies what was observed on real Yahoo data on 26 December 2026: about 50 sessions of 5-minute bars,
full 09:30 coverage in the active and next contract, patchy coverage in the one after that, and no data for expired contracts.
One assumption is not observed: that an expiring contract still has a 09:30 bar on its roll day."""
import json, math, random
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from v2.lm2 import cal, sources
from v2.lm2.futures import anchor_time
from v2.lm2.store import registry
from v2.lm2.util import config, parse_utc
from .conftest import synth

FULL = {s: dict(synth(s, r["frequency"], "2027-09-30", n=1100)) for s, r in registry().items()}


class Clock:
    def __init__(self, t):
        self.t = parse_utc(t)

    def now(self):
        return self.t.replace(microsecond=0)

    def sleep(self, s):
        self.t += timedelta(seconds=s)


@lru_cache(None)
def spot():
    g = random.Random(7); p, out = 7000.0, {}
    for d in cal.sessions():
        if "2026-06-01" <= d <= "2027-12-01":
            p *= math.exp(g.gauss(0, 0.01)); out[d] = p
    return out


class Vendor:
    name = "simulated"

    def __init__(self, clock, down=(), drop=()):
        self.c, self.down, self.drop, self.calls = clock, set(down), set(drop), []

    def bars(self, sym):
        k = sym.split(".")[0]; root, code, yy = k[:-3], k[-3], int(k[-2:]); m = {v: a for a, v in cal.MONTH_CODE.items()}[code]; exp = cal.third_friday(2000 + yy, m).isoformat(); t = self.c.now(); d0 = t.date().isoformat()
        if d0 > exp:
            raise sources.Unavailable(f"{sym}: HTTP 404")
        sp = config("futures.json")["roots"][root]; carry = 1 + 0.01 * ((2000 + yy - 2026) * 4 + (m - 12) / 3); ts, op = [], []
        for i in range(50, -1, -1):
            d = cal.shift(cal.on_or_before(d0), -i) if i else cal.on_or_before(d0); a = anchor_time(d)
            if a > t or (k, d) in self.drop:
                continue
            now_, nxt = cal.active_contract(root, sp, d), None
            nxt = cal.active_contract(root, sp, cal.on_or_after(now_["roll_date"]))
            active = k in (now_["contract"], nxt["contract"]) or f"{2000 + yy}-{m:02d}" < now_["contract_month"]
            if active or random.Random(f"{k}{d}").random() < 0.5:  # thin contracts often have no 09:30 bar
                ts.append(int(a.timestamp())); op.append(round(spot()[d] * carry * (4 if root == "NQ" else 1), 2))
        return ts, op

    def get(self, key, url):
        self.calls.append(key); t = self.c.now(); at = t.strftime("%Y-%m-%dT%H:%M:%SZ")
        if key in self.down:
            raise sources.Unavailable(f"{key}: simulated outage")
        reg = registry()
        if key in reg:
            pts = [(p, v) for p, v in FULL[key].items() if cal.release_time(p, reg[key]["release"]) <= t and p >= "2024-01-01"]; src = reg[key]["source"]
            if src == "fred":
                return "observation_date,X\n" + "".join(f"{p},{v}\n" for p, v in pts), at
            if src == "yahoo":
                return json.dumps({"chart": {"result": [{"meta": {}, "timestamp": [int(datetime.fromisoformat(p + "T20:00:00+00:00").timestamp()) for p, _ in pts], "indicators": {"quote": [{"close": [v for _, v in pts]}]}}]}}), at
            if src == "fiscaldata_dts":
                return json.dumps({"data": [{"record_date": p, "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": str(v), "close_today_bal": "null"} for p, v in pts]}), at
            return json.dumps({"repo": {"operations": [{"operationType": "Repo", "operationDate": p, "totalAmtAccepted": 0, "auctionStatus": "Results"} for p, _ in pts]}}), at
        if key == "VIX_FALLBACK":
            return "observation_date,VIXCLS\n" + "".join(f"{p},{v}\n" for p, v in FULL["VIX"].items() if cal.release_time(p, reg["VIX"]["release"]) <= t and p >= "2024-01-01"), at
        if key.startswith("TREASURY"):
            out = []
            for i in range(-6, 8):
                d = cal.shift(cal.on_or_before(t.date().isoformat()), i) if i else cal.on_or_before(t.date().isoformat())
                if datetime.fromisoformat(d).weekday() == 3:
                    out.append({"cusip": f"SIM{d}", "type": "Bill", "securityTerm": "13-Week", "announcementDate": cal.shift(d, -5), "competitiveAuctionCloseDate": cal.shift(d, -3), "issueDate": d, "offeringAmount": "80000000000", "maturingDate": d, "maturingSecuritiesType": "Bill", "privateHoldings": "70000000000", "somaHoldings": "0"})
            return json.dumps(out), at
        if key == "MSPD":
            me = (t.replace(day=1) - timedelta(days=1)).date().isoformat()
            return json.dumps({"data": [{"record_date": me, "maturity_date": (t + timedelta(days=20)).date().isoformat(), "security_class1_desc": "Bills Maturity Value", "security_class2_desc": "X", "outstanding_amt": "70000"}]}), at
        if key.startswith("FUT_"):
            if key.split("_")[1].split(".")[0][:2] in ("ES", "NQ"):
                ts, op = self.bars(key[4:]); p, x = op[-1], int((t - timedelta(minutes=10)).timestamp())
            else:
                p, x = 100.0, int((t - timedelta(minutes=10)).timestamp())
            return json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": p, "regularMarketTime": x}}]}}), at
        if key.startswith("BARS_"):
            ts, op = self.bars(key[5:])
            return json.dumps({"chart": {"result": [{"meta": {}, "timestamp": ts, "indicators": {"quote": [{"open": op}]}}]}}), at
        raise sources.Unavailable(key)
