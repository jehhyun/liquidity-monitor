"""Build, redact and validate snapshots."""
from datetime import timedelta
from . import CODE_VERSION, SCHEMA_VERSION, cal, events, flows, futures
from .pillars import Engine
from .store import counts
from .util import ROOT, config, config_hash, iso, load_json, now, parse_utc, rnd, sha


def usable_until(cutoff):
    """Usable to one hour after the same clock time on the next NYSE session; degraded for one more session."""
    from zoneinfo import ZoneInfo
    from .util import local_to_utc
    c = parse_utc(cutoff); ny = c.astimezone(ZoneInfo("America/New_York")); d = ny.date().isoformat(); hm = ny.strftime("%H:%M")
    g = timedelta(minutes=config("schedule.json")["usability"]["grace_minutes"])
    a, b = cal.shift(d, 1), cal.shift(d, 2)
    return local_to_utc(a, hm, "America/New_York") + g, local_to_utc(b, hm, "America/New_York") + g


def issued_index(folder, session, cutoff, calc, config_h):
    """Earlier live snapshots from the same slot with identical rules. Used only for issued momentum."""
    from pathlib import Path
    from zoneinfo import ZoneInfo
    c = parse_utc(cutoff); best = {}
    for p in sorted(Path(folder).glob("*.json")) if folder and Path(folder).exists() else []:
        s = load_json(p)
        if s["session"] == session and s["mode"] == "live" and s["calculation_version"] == calc and s["config_hash"] == config_h and parse_utc(s["computed_at"]) <= c and parse_utc(s["information_cutoff"]) < c:
            d = parse_utc(s["information_cutoff"]).astimezone(ZoneInfo("America/New_York")).date().isoformat()
            if d not in best or s["information_cutoff"] > best[d]["cutoff"]:
                best[d] = {"ny_date": d, "cutoff": s["information_cutoff"], "snapshot_id": s["snapshot_id"], "scores": {k: v["condition"] for k, v in s["pillars"].items()}}
    return [best[d] for d in sorted(best)]


def build(store, cutoff, session, aux=None, run_id=None, mode="live", computed_at=None, issued_from=None, run_mode="collection_only"):
    """aux holds collected non-series inputs: treasury (records), mspd, futures_quotes, each with received_at."""
    c = parse_utc(cutoff); aux = aux or {}
    from zoneinfo import ZoneInfo
    ch = config_hash(); issued = issued_index(issued_from, session, c, CODE_VERSION, ch)
    e = Engine(store, c, issued=issued); r = e.run(); d = c.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    ok = lambda k: aux.get(k) and parse_utc(aux[k]["received_at"]) <= c
    tr = aux["treasury"]["records"] if ok("treasury") else None
    ev = flows.from_treasury(tr, aux["treasury"]["received_at"]) if tr is not None else []
    if tr is not None and ok("mspd"):
        cov = {(x["settlement_date"], "Bill" if "BILL" in x["event_id"] else "Coupon") for x in ev if x["kind"] == "maturity"}
        ev += flows.from_mspd(aux["mspd"]["rows"], aux["mspd"]["record_date"], aux["mspd"]["received_at"], cov)
    proof = flows.evidence({k: aux[k] for k in aux if ok(k)}, c)
    end = cal.shift(d, 20); ev_all = ev  # the plan comparison also needs settlements between the last balance date and today
    ev = sorted([x for x in ev if d <= x["settlement_date"] <= end], key=lambda x: (x["settlement_date"], x["event_id"]))
    ind = {}
    for s in e.cfg["separate_indicators"]:
        rows = [x for x in e.data[s] if x["value"] is not None]
        ind[s] = {"value": rows[-1]["value"], "period": rows[-1]["period"], "units": rows[-1]["units"], "freshness": e.fresh[s]["status"], "null_reason": None} if rows else \
                 {"value": None, "period": None, "units": store.reg[s]["units"], "freshness": "missing", "null_reason": "not_collected"}
    obs = []
    for s in sorted(e.data):
        rows = [x for x in e.data[s] if x["value"] is not None]
        x = rows[-1] if rows else None
        obs.append({"series_id": s, "obs_id": x and x["obs_id"], "period": x and x["period"], "value": x and x["value"], "units": store.reg[s]["units"], "source": x["source"] if x else store.reg[s]["source"],
                    "release_ts": x and x["release_ts"], "release_ts_basis": x and x["release_ts_basis"], "received_at": x and x["received_at"], "vintage": x and x["vintage"], "origin": x and x["origin"], "transport": x and x["transport"],
                    "redistribution": store.reg[s]["redistribution"], **{"freshness": e.fresh[s]["status"], "missed_releases": e.fresh[s]["missed_releases"], "expected_period": e.fresh[s]["expected_period"]}})
    u1, u2 = usable_until(c)
    numeric = {"pillars": r["pillars"], "composites": r["composites"], "regime": r["regime"], "separate_indicators": ind, "net_liquidity": flows.net_liquidity_variants(e),
               "flows": {"status": proof["treasury_announced"]["status"], "evidence": proof, "events": ev, "current_session": flows.current_session(ev, d, c, proof),
                         "windows": {f"next_{h}": flows.aggregate(ev, None, d, h, proof) for h in (1, 5, 20)},
                         "treasury_plan": flows.treasury_plan(config("treasury_plan.json"), e.data["TGA_DAILY"], ev_all, c) if proof["treasury_announced"]["status"] == "current" else {"status": "unavailable", "null_reason": "treasury_announced_" + proof["treasury_announced"]["status"]},
                         "fed_operations": {"status": "unavailable", "null_reason": "no_verified_schedule_source"}},
               "events": {"scheduled": events.scheduled(c), "auctions": [a for a in events.auctions(tr or [], c) if cal.shift(d, -10) <= a["scheduled_at"][:10]]},
               "futures": futures.observe(aux.get("futures_quotes", {}).get("quotes", {}) if ok("futures_quotes") else {}, c), "observations": obs}
    # digest of every input that can move a number
    inputs = sha({"obs": [[o["obs_id"], o["freshness"]] for o in obs], "store": {s: sha([[x["obs_id"], x["value"]] for x in e.data[s]], 16) for s in sorted(e.data)},
                  "aux": {k: sha(aux[k], 16) for k in sorted(aux) if ok(k)}, "issued": issued})
    sid = f"{c.strftime('%Y%m%dT%H%M%SZ')}-{session}-{sha([ch, CODE_VERSION, inputs, mode], 10)}"
    snap = {"schema_version": SCHEMA_VERSION, "snapshot_id": sid, "mode": mode, "session": session, "information_cutoff": iso(c), "computed_at": iso(computed_at or now()), "run_id": run_id or f"manual-{iso(now())}",
            "calculation_version": CODE_VERSION, "pillar_config_version": e.cfg["calc_version"], "config_hash": ch, "inputs_hash": inputs, "usable_until": iso(u1), "degraded_until": iso(u2), "status": "experimental_shadow", "run_mode": run_mode,
            "v1_remains_authoritative": True, **numeric, "commentary": None}
    snap["data_quality"] = quality(snap)
    snap["numeric_hash"] = numeric_hash(snap)
    return snap


VOLATILE = ("computed_at", "run_id", "commentary", "numeric_hash", "public_numeric_hash", "view", "run_mode")


def numeric_hash(s):
    return sha({k: v for k, v in s.items() if k not in VOLATILE})


def quality(s):
    """Overall level is the worst section. Consumers that use one section should read that section."""
    ps = s["pillars"]; null = [k for k, p in ps.items() if p["condition"] is None]
    st = {k: [o["series_id"] for o in s["observations"] if o["freshness"] == k] for k in ("delayed", "stale", "missing")}
    fl = s["flows"]["evidence"]; bad = [f"{k}_{v['status']}" for k, v in fl.items() if v["status"] != "current"]
    fs = {f["root"]: futures.quote_status(f, s["information_cutoff"])["status"] for f in s["futures"]}; q = [k for k, v in fs.items() if v == "missing"]; old = [k for k, v in fs.items() if v == "stale"]
    sec = {"pillars": "unusable" if len(null) == 4 else "degraded" if null or st["stale"] or st["missing"] else "ok",
           "flows": "unusable" if fl["treasury_announced"]["status"] in ("missing", "empty") else "degraded" if bad else "ok", "futures": "unusable" if len(q) == len(s["futures"]) else "degraded" if q or old else "ok"}
    level = "unusable" if sec["pillars"] == "unusable" else "degraded" if any(v != "ok" for v in sec.values()) else "ok"
    return {"level": level, "sections": sec, "reasons": [f"pillar_null:{k}" for k in null] + [f"series_{k}:{x}" for k in ("stale", "missing") for x in st[k]] + bad + [f"futures_missing:{x}" for x in q] + [f"futures_stale:{x}" for x in old],
            "pillars_available": 4 - len(null), "pillars_null": null, "delayed_series": st["delayed"], "stale_series": st["stale"], "missing_series": st["missing"]}


def input_quality(snap, store, report=None, stages=None, forecasts=None):
    """One public row per snapshot: is each kind of input available, and did this run collect it? Contains no licensed value.

    It sits beside the snapshot, not inside it, so snapshots still satisfy the original 2.0.0 schema."""
    report = report or {}; obs = {o["series_id"]: o for o in snap["observations"]}; reg = store.reg; rank = ["available", "delayed", "stale", "missing"]; groups = {}
    for g in ("macro", "credit_spreads", "vix", "move"):
        ser = {}
        for sid, s in reg.items():
            if s["input_group"] != g or sid not in obs:
                continue
            o, r = obs[sid], report.get(sid, {})
            ser[sid] = {"status": {"current": "available"}.get(o["freshness"], o["freshness"]), "latest_period": o["period"], "expected_period": o["expected_period"], "source": o["source"], "collected_this_run": r.get("status") == "ok" if r else None,
                        "fallback_used": r.get("fallback"), "error": r.get("error") or r.get("primary_error"), "values_revised_this_run": r.get("revised"), "rows_outside_series_calendar": sum(not counts(s, x["period"]) for x in store.rows(sid))}
        groups[g] = {"status": max((v["status"] for v in ser.values()), key=rank.index), "series": ser}
    cfg = config("futures.json"); fr = {}
    for f in snap["futures"]:
        fr[f["root"]] = {**futures.quote_status(f, snap["information_cutoff"]), "contract": f["contract"], "traded_at": f["traded_at"], "error": report.get(f"FUTURES_{f['root']}", {}).get("error")}
    st = [v["status"] for v in fr.values()]
    groups["futures_prices"] = {"status": "available" if set(st) == {"available"} else "missing" if set(st) == {"missing"} else "partial" if "missing" in st else "stale", "provider": cfg["provider"], "roots": fr}
    return {"snapshot_id": snap["snapshot_id"], "information_cutoff": snap["information_cutoff"], "groups": groups, "stages": stages or {}, "forecasts": forecasts}


def redact(s):
    """Public view: restricted values and any statistic from which they could be read directly are withheld."""
    import copy
    p = copy.deepcopy(s); reg = {x["id"]: x for x in config("registry.json")["series"]}
    lock = lambda ids: any(reg[i]["redistribution"] == "restricted" for i in ids)
    for x in p["pillars"].values():
        for k in x["components"]:
            k["withheld"] = lock(k["series"])
            if k["withheld"]:
                for f in ("raw_value", "trailing_mean", "trailing_sd"):
                    k[f] = None
    for o in p["observations"]:
        o["withheld"] = o["redistribution"] == "restricted" and o["value"] is not None
        if o["withheld"]:
            o["value"] = None
    for q in p["futures"]:
        q["withheld"] = q["price"] is not None
        q["price"] = None
    p["view"] = "public"
    p["public_numeric_hash"] = numeric_hash({k: v for k, v in p.items() if k != "numeric_hash"})
    return p


def validate(snap):
    import jsonschema, math
    jsonschema.Draft202012Validator(load_json(ROOT.parent / "docs/v2/schema.json"), format_checker=jsonschema.FormatChecker()).validate(snap)

    def walk(x, path=""):
        if isinstance(x, float) and not math.isfinite(x):
            raise ValueError(f"non-finite number at {path}")
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, f"{path}.{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}[{i}]")
    walk(snap)
    for k, p in snap["pillars"].items():
        if p["condition"] is not None:
            t = 50 + sum(c["contribution_points"] or 0 for c in p["components"])
            if abs(t - p["condition"]) > 0.01:
                raise ValueError(f"{k}: contributions do not add up to the score")
        elif not p["null_reason"]:
            raise ValueError(f"{k}: null without a reason")
    if parse_utc(snap["computed_at"]) < parse_utc(snap["information_cutoff"]) and snap["mode"] == "live":
        raise ValueError("computed before its own cutoff")
    return True
