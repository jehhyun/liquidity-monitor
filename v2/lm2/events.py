"""Event ledger: scheduled releases, auctions and expectations. Missing consensus stays null."""
from . import cal
from .util import config, iso, local_to_utc, parse_utc, rnd


def surprise(actual, expectation, prior=None, min_history=8):
    """actual - expectation in native units. Null, never zero, when either side is missing."""
    if expectation is None or expectation.get("value") is None:
        return {"value": None, "standardized": None, "reason": (expectation or {}).get("reason", "no_eligible_expectation")}
    if actual is None:
        return {"value": None, "standardized": None, "reason": "not_released"}
    if parse_utc(expectation["observed_at"]) >= parse_utc(actual["released_at"]):
        return {"value": None, "standardized": None, "reason": "expectation_not_before_release"}
    v = actual["value"] - expectation["value"]
    p = prior or []
    std = None
    if len(p) >= min_history:
        m = sum(p) / len(p); sd = (sum((x - m) ** 2 for x in p) / (len(p) - 1)) ** 0.5
        std = v / sd if sd > 0 else None
    return {"value": rnd(v), "standardized": rnd(std, 4), "reason": None if std is not None else "standardization_needs_%d_prior_surprises" % min_history}


def scheduled(cutoff, sessions_ahead=20):
    cfg = config("events.json"); c = parse_utc(cutoff); d = c.date().isoformat()
    end = cal.shift(d, sessions_ahead); out = []
    for e in cfg["scheduled"]:
        t = local_to_utc(e["scheduled_local"][:10], e["scheduled_local"][11:16], e["tz"])
        if t > c and e["scheduled_local"][:10] <= end:
            out.append({"event_id": e["event_id"], "type": e["type"], "reference_period": e["reference_period"], "scheduled_at": iso(t), "source": e["source"], "time_basis": e.get("time_basis", "official"),
                        "expectation": None, "actual": None, "surprise": None, "surprise_reason": cfg["expectations"]["reason"]})
    return out


def auctions(records, cutoff):
    """Upcoming and completed auctions known at the cutoff. Results appear only after the auction."""
    c = parse_utc(cutoff); out = []; seen = set()
    for r in records:
        day = (r.get("competitiveAuctionCloseDate") or r.get("auctionDate") or "")[:10]
        if not day or (r["cusip"], day) in seen:
            continue
        seen.add((r["cusip"], day))
        hh = r.get("competitiveAuctionCloseTime") or "01:00 PM"
        h, m = int(hh[:2]) % 12 + (12 if "PM" in hh else 0), hh[3:5]
        t = local_to_utc(day, f"{h:02d}:{m}", "America/New_York")
        tot = float(r.get("grandTotalParAwarded") or 0); done = t <= c and tot > 0
        sh = lambda k: rnd(float(r[k]) / tot * 100, 2) if done and r.get(k) else None
        num = lambda k: float(r[k]) if done and r.get(k) else None
        out.append({"event_id": f"AUCTION-{r['cusip']}-{day}", "type": "TREASURY_AUCTION", "cusip": r["cusip"], "term": r.get("securityTerm"), "security_type": r.get("type") or r.get("securityType"),
                    "scheduled_at": iso(t), "settlement_date": (r.get("issueDate") or "")[:10], "offering_b": rnd(float(r.get("offeringAmount") or 0) / 1e9), "status": "completed" if done else "scheduled",
                    "result": {"high_yield": num("highYield"), "high_discount_rate": num("highDiscountRate"), "bid_to_cover": num("bidToCoverRatio"), "dealer_share_pct": sh("primaryDealersCompetitiveParAwarded"),
                               "direct_share_pct": sh("directBiddersCompetitiveParAwarded"), "indirect_share_pct": sh("indirectBiddersCompetitiveParAwarded")} if done else None,
                    "expectation": None, "surprise": None, "surprise_reason": "no_when_issued_yield_source"})
    return sorted(out, key=lambda e: (e["scheduled_at"], e["event_id"]))
