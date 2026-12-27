import json, math, random, sys
from datetime import timedelta
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from v2.lm2 import cal
from v2.lm2.store import Store, registry
from v2.lm2.util import iso, parse_utc

BASE = {"WALCL": 6.7e6, "WTREGEN": 8e5, "WRESBAL": 3e6, "RRPONTSYD": 1.0, "SOFR": 4.17, "IORB": 4.15, "T5YIE": 2.2, "T10YIE": 2.2, "DFII5": 2.6, "DGS5": 4.8, "DCOILWTICO": 80, "NFCICREDIT": 0.01,
        "HY_OAS": 3.5, "IG_OAS": 1.0, "VIX": 17, "MOVE": 85, "TGA_DAILY": 872525, "SRF_USAGE": 0}


def synth(sid, freq, end, n=620, seed=1):
    """Deterministic synthetic history. For tests only."""
    rng = random.Random(f"{sid}{seed}"); x = 0.0; out = []
    if freq == "weekly":
        from datetime import date
        wd = 4 if sid == "NFCICREDIT" else 2
        d = date.fromisoformat(end)
        while d.weekday() != wd:
            d -= timedelta(1)
        days = [(d - timedelta(7 * i)).isoformat() for i in range(130)][::-1]
    else:
        s = cal.sessions(); i = s.index(cal.on_or_before(end)); days = s[i - n + 1:i + 1]
    for d in days:
        x = 0.95 * x + rng.gauss(0, 0.01); out.append((d, round(BASE[sid] * (1 + x) + 1e-6, 5)))
    return out


@pytest.fixture
def make_store(tmp_path):
    def f(end="2026-12-23", received="2026-12-24T13:00:00Z", skip=(), stop=None, name="priv"):
        st = Store(tmp_path / name / "observations", tmp_path / name / "public"); c = parse_utc(received)
        for sid, s in registry().items():
            if sid in skip:
                continue
            pts = [p for p in synth(sid, s["frequency"], (stop or {}).get(sid, end)) if cal.release_time(p[0], s["release"]) <= c]
            st.add(sid, pts, received, "backfill", "fixture")
        return st
    return f


@pytest.fixture
def aux():
    p = json.loads((Path(__file__).parent / "fixtures/treasury_sample.json").read_text())
    at = "2026-12-24T13:00:00Z"; q = {"price": 7400.0, "traded_at": "2026-12-24T14:05:00Z", "received_at": "2026-12-24T14:15:00Z"}
    return {"treasury": {"records": p, "received_at": at}, "futures_quotes": {"received_at": "2026-12-24T14:15:00Z", "provider": "yahoo", "errors": {}, "quotes": {k: dict(q) for k in ("ESH27.CME", "NQH27.CME", "ZNH27.CBT", "GCG27.CMX", "CLG27.NYM")}},
            "mspd": {"received_at": at, "record_date": "2026-11-30", "rows": [{"maturity_date": "2027-01-05", "security_class1_desc": "Bills Maturity Value", "security_class2_desc": "912797WN3", "outstanding_amt": "194235.5"}]}}
