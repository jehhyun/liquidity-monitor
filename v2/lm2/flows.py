"""Dated Treasury debt ledger, window totals and evidence coverage.

Sign convention for signed_par_b: a maturity repaid to private holders is positive, a new issue is negative.
Amounts are par. They are not cash proceeds, not a forecast of bank reserves, and not a complete account of Treasury cash."""
from datetime import datetime
from . import cal
from .util import config, iso, local_to_utc, parse_utc, rnd, sha

B = 1e9


def _d(s):
    return s[:10] if s else None


def from_treasury(records, received_at):
    """TreasuryDirect TA_WS announced/auctioned records -> settlement and maturity events.

    offeringAmount excludes SOMA add-ons, which are exchanges with the Fed and move no private cash.
    privateHoldings is the privately held amount maturing on the settlement date. Several announcements
    repeat it, so maturity events are keyed by date and security class and counted once."""
    ev = {}
    for r in records:
        issue = _d(r.get("issueDate")); amt = float(r.get("offeringAmount") or 0)
        if not issue or not amt:
            continue
        ann = _d(r.get("announcementDate"))
        ann_ts = iso(local_to_utc(ann, "11:00", "America/New_York")) if ann else None
        done = float(r.get("grandTotalParAwarded") or 0) > 0
        e = {"event_id": f"UST-ISSUE-{r['cusip']}-{issue}", "route": "treasury_debt_settlement", "kind": "issuance_settlement", "settlement_date": issue,
             "announced_at": ann_ts, "announced_at_basis": "date official; 11:00 ET assumed", "amount_b": rnd(amt / B), "signed_par_b": rnd(-amt / B),
             "status": "announced", "auctioned": done, "confidence_basis": "official offering amount, excluding Federal Reserve add-ons", "source": "TreasuryDirect TA_WS",
             "description": f"{r.get('securityTerm')} {r.get('type') or r.get('securityType')} {r['cusip']}", "received_at": iso(received_at)}
        ev[e["event_id"]] = e
        ph, md, cl = float(r.get("privateHoldings") or 0), _d(r.get("maturingDate")), r.get("maturingSecuritiesType")
        if ph and md and cl:
            m = {"event_id": f"UST-MATURE-{cl.upper()}-{md}", "route": "treasury_debt_settlement", "kind": "maturity", "settlement_date": cal.on_or_after(md),
                 "announced_at": ann_ts, "announced_at_basis": e["announced_at_basis"], "amount_b": rnd(ph / B), "signed_par_b": rnd(ph / B), "status": "announced",
                 "confidence_basis": "official estimate of privately held maturing amount", "source": "TreasuryDirect TA_WS", "description": f"Privately held maturing {cl.lower()}s",
                 "soma_amount_b": rnd(float(r.get("somaHoldings") or 0) / B), "received_at": iso(received_at)}
            old = ev.get(m["event_id"])
            if not old or (old["announced_at"] or "") <= (m["announced_at"] or ""):
                ev[m["event_id"]] = m
    return list(ev.values())


def from_mspd(rows, record_date, received_at, covered_dates):
    """Total outstanding amounts by maturity date. Used only as gross context where no announcement exists.

    These totals include Fed holdings, so they carry no private-liquidity effect."""
    agg = {}
    for r in rows:
        if r.get("outstanding_amt") in (None, "null"):
            continue
        k = (r["maturity_date"], "Bill" if "Bill" in r["security_class1_desc"] else "Coupon")
        agg[k] = agg.get(k, 0) + float(r["outstanding_amt"]) / 1000
    return [{"event_id": f"UST-OUTSTANDING-{c.upper()}-{d}", "route": "context_only", "kind": "maturity_gross_outstanding", "settlement_date": cal.on_or_after(d), "announced_at": None,
             "announced_at_basis": f"MSPD {record_date}", "amount_b": rnd(a, 3), "signed_par_b": None, "status": "estimated",
             "confidence_basis": "month-end outstanding including Fed holdings; later reopenings not included", "source": "Fiscal Data MSPD table 3", "description": f"Maturing {c.lower()}s, total outstanding", "received_at": iso(received_at)}
            for (d, c), a in sorted(agg.items()) if (d, c) not in covered_dates]


EXCLUDED = ["Treasury spending and tax receipts", "coupon interest", "difference between par and the cash price paid", "Federal Reserve purchases, sales and add-ons",
            "how buyers finance the purchase (deposits, repo or money funds)", "effect on bank reserves"]
LIMITS_H = {"treasury_announced": 30, "mspd": 30}  # hours since receipt


def evidence(aux, cutoff):
    """Status of each required source at the cutoff: current, stale, empty or missing. Only 'current' supports completeness."""
    from datetime import date, timedelta
    c = parse_utc(cutoff); out = {}
    for key, rows, name in (("treasury_announced", (aux.get("treasury") or {}).get("records"), "treasury"), ("mspd", (aux.get("mspd") or {}).get("rows"), "mspd")):
        a = aux.get(name)
        if not a or parse_utc(a["received_at"]) > c:
            out[key] = {"status": "missing", "received_at": None, "age_hours": None, "rows": 0}
            continue
        age = (c - parse_utc(a["received_at"])).total_seconds() / 3600
        st = "empty" if not rows else "stale" if age > LIMITS_H[key] else "current"
        e = {"status": st, "received_at": a["received_at"], "age_hours": rnd(age, 2), "rows": len(rows or [])}
        if key == "mspd":
            e["record_date"] = a.get("record_date")
            # each statement covers a month end and is published early the next month; older than about 40 days means one was missed
            if st == "current" and (c.date() - date.fromisoformat(a["record_date"])).days > 40:
                e["status"] = "stale"
        out[key] = e
    return out


def _totals(rows):
    iss = [e for e in rows if e["kind"] == "issuance_settlement"]; mat = [e for e in rows if e["kind"] == "maturity"]
    return iss, mat


def coverage(ev, unresolved, iss_mat):
    bad = {k: v["status"] for k, v in ev.items() if v["status"] != "current"}
    if ev["treasury_announced"]["status"] in ("missing", "empty"):
        return "unavailable", [f"{k}_{s}" for k, s in bad.items()]
    if bad:
        return "unknown", [f"{k}_{s}" for k, s in bad.items()]
    if unresolved:
        return "partial", ["maturity_without_announced_refinancing"]
    return "complete", []


def aggregate(events, tga_projection, as_of_date, horizon, ev=None):
    """Announced net over the next `horizon` sessions, with every cash flow on exactly one route.

    tga_projection: optional {"change_b": x, "contains": [event ids]}. A projected TGA increase already contains
    the settlements listed in `contains`, so those are shown but not added again.
    ev: evidence(); without it completeness is 'unknown'. Missing evidence can only lower completeness."""
    ev = ev or {"treasury_announced": {"status": "unverified"}, "mspd": {"status": "unverified"}}
    days = [cal.shift(as_of_date, i) for i in range(1, horizon + 1)]
    win = [e for e in events if e["settlement_date"] in days]
    known = [e for e in win if e["signed_par_b"] is not None]
    inside = set((tga_projection or {}).get("contains", []))
    counted = [e for e in known if e["event_id"] not in inside]
    net = sum(e["signed_par_b"] for e in counted) - (tga_projection["change_b"] if tga_projection else 0)
    iss, mat = _totals(known)
    unresolved = [{"date": e["settlement_date"], "item": e["description"], "gross_b": e["amount_b"], "reason": "maturity_known_but_refinancing_not_announced"} for e in win if e["route"] == "context_only"]
    st, why = coverage(ev, unresolved, known)
    usable = st != "unavailable" and (known or tga_projection)
    ann = [e["settlement_date"] for e in events if e["kind"] == "issuance_settlement"]
    return {"horizon_sessions": horizon, "first_date": days[0], "last_date": days[-1],
            "offering_amounts_b": rnd(sum(e["amount_b"] for e in iss), 3) if usable else None, "private_maturities_b": rnd(sum(e["amount_b"] for e in mat), 3) if usable else None,
            "announced_net_settlement_b": rnd(net, 3) if usable else None, "null_reason": None if usable else "required_source_unavailable" if st == "unavailable" else "no_announced_flows_in_window",
            "coverage": {"status": st, "reasons": why, "evidence": {k: v["status"] for k, v in ev.items()}, "evidence_as_of": min([v["received_at"] for v in ev.values() if v.get("received_at")], default=None),
                         "announcements_reach": max(ann, default=None)}, "complete": st == "complete",
            "tga_projection_used_b": tga_projection and tga_projection["change_b"], "contained_in_tga_projection": sorted(e["event_id"] for e in known if e["event_id"] in inside),
            "unresolved": unresolved, "event_ids": sorted(e["event_id"] for e in win), "definition": "Announced privately held maturities minus announced offering amounts, at par", "excludes": EXCLUDED}


def current_session(events, day, cutoff, ev):
    """Settlements dated today. Kept apart from next_1/5/20, which start tomorrow. Whether cash has moved yet is not known."""
    s = cal.is_session(day); rows = [e for e in events if e["settlement_date"] == day and e["signed_par_b"] is not None]
    iss, mat = _totals(rows); c = parse_utc(cutoff); bad = ev["treasury_announced"]["status"] != "current"
    phase = None if not s else "before_open" if c < cal.session_open(day) else "after_close" if c >= cal.session_close(day) else "during_session"
    return {"date": day, "is_session": s, "phase": phase, "settlement_state": "not_verified" if rows else None, "offering_amounts_b": rnd(sum(e["amount_b"] for e in iss), 3) if s and not bad else None,
            "private_maturities_b": rnd(sum(e["amount_b"] for e in mat), 3) if s and not bad else None, "announced_net_settlement_b": rnd(sum(e["signed_par_b"] for e in rows), 3) if s and not bad else None,
            "event_ids": sorted(e["event_id"] for e in rows), "null_reason": None if s and not bad else "not_a_session" if not s else "treasury_announced_" + ev["treasury_announced"]["status"],
            "note": "Dated today. The time cash moves is not modelled, so nothing here is assumed to have settled at midnight or by the cutoff."}


def treasury_plan(plan, tga_rows, events, cutoff):
    """Compare Treasury's published quarter-end cash assumption with the latest daily balance."""
    if not tga_rows:
        return {"status": "unavailable", "null_reason": "no_daily_tga_balance"}
    c = parse_utc(cutoff); today = c.date().isoformat(); last = tga_rows[-1]
    if parse_utc(plan["announced_at"]) > c:
        return {"status": "unavailable", "null_reason": "plan_not_announced_by_cutoff"}
    nxt = next((a for a in plan["assumptions"] if a["quarter_end"] >= today), None)
    if not nxt:
        return {"status": "unavailable", "null_reason": "no_current_quarter_assumption"}
    bal = last["value"] / 1000
    win = [e for e in events if e["route"] == "treasury_debt_settlement" and last["period"] < e["settlement_date"] <= nxt["quarter_end"]]
    debt = -sum(e["signed_par_b"] for e in win)  # par raised from private holders
    implied = nxt["cash_balance_assumption"] - bal
    return {"status": "estimated", "quarter_end": nxt["quarter_end"], "latest_balance_b": rnd(bal, 3), "latest_balance_date": last["period"], "assumed_quarter_end_balance_b": nxt["cash_balance_assumption"],
            "implied_tga_change_b": rnd(implied, 3), "of_which_announced_net_debt_par_b": rnd(debt, 3), "implied_other_flows_b": rnd(implied - debt, 3), "contains": sorted(e["event_id"] for e in win), "source": plan["source"],
            "note": "A planning assumption, not a daily forecast. It is shown for reconciliation and is not added to the known net flow, because the debt settlements are already inside it."}


def net_liquidity_variants(engine):
    def last(s):
        r = [x for x in engine.data[s] if x["value"] is not None]
        return r[-1] if r else None
    out = {}
    a, t = last("WALCL"), last("WTREGEN")
    if a and t and a["period"] == t["period"]:
        w = a["period"]; rr = next((x for x in reversed(engine.data["RRPONTSYD"]) if x["value"] is not None and x["period"] <= w), None)
        base = (a["value"] - t["value"]) / 1000
        out["net_liquidity_v1"] = {"value_b": rnd(base - rr["value"], 3) if rr else None, "definition": "WALCL - WTREGEN - RRPONTSYD, all on the H.4.1 Wednesday", "period": w,
                                   "difference_from_v1_display": "v1 subtracts the latest daily RRP from the Wednesday levels; here all three use the same date"}
        out["net_liquidity_ex_rrp"] = {"value_b": rnd(base, 3), "definition": "WALCL - WTREGEN", "period": w}
    d = last("TGA_DAILY")
    if a and d:
        out["net_liquidity_daily_tga"] = {"value_b": rnd((a["value"] - d["value"]) / 1000, 3), "definition": "Latest WALCL - latest daily TGA closing balance (mixed dates)", "period": d["period"], "walcl_period": a["period"]}
    return out
