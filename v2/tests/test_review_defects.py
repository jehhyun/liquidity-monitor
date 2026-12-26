"""Defects found in the independent review of commit ddab336. Written before the fixes."""
import copy, json, shutil
import numpy as np
import pytest
from v2.lm2 import cal, experiment as X, pilot, publish, reader, snapshot
from v2.lm2.pillars import Engine
from v2.lm2.store import Store
from v2.lm2.util import config, parse_utc, read_jsonl

CUT = "2026-12-24T14:20:00Z"


def _flows(store, aux):
    return snapshot.build(store, CUT, "pre_us_open", aux, computed_at=CUT)


@pytest.fixture
def aux_full(aux):
    a = copy.deepcopy(aux)
    a["mspd"] = {"received_at": "2026-12-24T13:00:00Z", "record_date": "2026-11-30", "rows": [
        {"maturity_date": "2027-01-05", "security_class1_desc": "Bills Maturity Value", "security_class2_desc": "912797WN3", "outstanding_amt": "194235.5"}]}
    return a


def test_missing_mspd_never_improves_completeness(make_store, aux_full):
    st = make_store(); full = _flows(st, aux_full); a = dict(aux_full); a.pop("mspd"); cut = _flows(st, a)
    assert full["flows"]["windows"]["next_20"]["complete"] is False
    assert cut["flows"]["windows"]["next_20"]["complete"] is False and cut["data_quality"]["level"] != "ok"


def test_empty_treasury_payload_is_not_complete(make_store, aux_full):
    a = copy.deepcopy(aux_full); a["treasury"]["records"] = []
    s = _flows(make_store(), a)
    assert not any(w["complete"] for w in s["flows"]["windows"].values()) and s["data_quality"]["level"] != "ok"


def test_drawdown_needs_history_not_one_price():
    f = pilot.baseline_features("ES", "2026-12-24", {("ESH27", "2026-12-23"): 7000.0}, 17)
    assert all(v is None for k, v in f.items() if k.startswith("drawdown") and "window" not in k and "missing" not in k and "reason" not in k)


def test_missing_raw_input_does_not_silence_other_models():
    g = np.random.default_rng(0); raw = ["raw_move_level"]; rows = []
    for i in range(200):
        r = {c: float(g.normal()) for c in X.BASE + ["avg", "liquidity", "credit", "inflation", "volatility"] + raw}
        rows.append(dict(r, idx=i, date=str(i), y=float(g.normal()), matured=i + 5))
    rows[-1]["raw_move_level"] = None
    p = X.walk_forward(rows, raw, {"fit": config("experiment.json")["P1_primary"]["fit"]})[-1]["pred"]
    assert set(p) == {"M0_mean", "M1_vix", "M2_baseline", "M3_average", "M4_pillars"}


def test_revision_to_a_distant_value_does_not_postpone_later_ones(make_store):
    st = make_store(); c = parse_utc("2026-12-23T14:20:00Z")
    at = lambda e: e.series["hy_oas_level"].p[e.series["hy_oas_level"].at(c)] if hasattr(e.series["hy_oas_level"], "p") else e.series["hy_oas_level"].period_at(c)
    before = at(Engine(st, "2026-12-29T15:00:00Z")); score = Engine(st, "2026-12-29T15:00:00Z").scores_at(c)["credit"]["score"]
    st.add("HY_OAS", [("2026-08-06", 2.99)], "2026-12-29T14:00:00Z")
    e = Engine(st, "2026-12-29T15:00:00Z")
    assert at(e) == before and e.scores_at(c)["credit"]["score"] == score  # the earlier vintage is used for the earlier cutoff


def test_missing_receipt_ledger_is_no_data_not_a_crash(tmp_path):
    (tmp_path / "feed.json").write_text(json.dumps({"format": "lm2-feed", "interface_version": "2.0.0"}))
    assert reader.read_as_of(tmp_path, "2026-12-28T14:30:00Z")["usability"] == "none"


def test_late_anchor_does_not_enter_an_earlier_forecast(tmp_path):
    rows = [{"key": f"ESH27:{d}", "contract": "ESH27", "date": d, "price": 7000.0 + i, "origin": "live", "received_at": "2026-12-23T15:00:00Z"} for i, d in enumerate(["2026-12-21", "2026-12-22"])]
    rows.append({"key": "ESH27:2026-12-23", "contract": "ESH27", "date": "2026-12-23", "price": 1.0, "origin": "live", "received_at": "2026-12-24T14:21:00Z"})
    A = pilot.anchors_from(rows, "2026-12-24T14:20:00Z")
    assert ("ESH27", "2026-12-23") not in A and len(A) == 2
