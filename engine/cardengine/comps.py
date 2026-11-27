from __future__ import annotations

import math
import re
import statistics
from typing import Any

from rapidfuzz import fuzz

LOT_WORDS = re.compile(r"\b(LOT|LOTS|YOU PICK|PICK YOUR|CHOOSE|COMPLETE SET|BASE SET|TEAM SET|\d+\s?CARDS?)\b", re.I)
GRADED_WORDS = re.compile(r"\b(PSA|BGS|SGC|CGC|TAG|HGA|CSG|BECKETT)\s?\d", re.I)


def build_queries(values: dict[str, Any]) -> list[str]:
    """Strict-to-loose search phrases; later ones drop the narrowest terms."""
    wrestler = values.get("wrestler")
    if not wrestler:
        return []
    year = str(values.get("year") or "")
    card_set = str(values.get("set") or "")
    number = values.get("card_number")
    parallel = values.get("parallel")
    serial_run = values.get("print_run")
    parts = [year, card_set, wrestler]
    queries = []
    strict = parts + ([f"#{number}"] if number else []) + ([parallel] if parallel else []) + ([f"/{serial_run}"] if serial_run else [])
    queries.append(" ".join(p for p in strict if p))
    if parallel or serial_run:
        queries.append(" ".join(p for p in parts + ([f"#{number}"] if number else []) if p))
    queries.append(" ".join(p for p in parts if p))
    queries.append(" ".join(p for p in [year, wrestler, "wrestling card"] if p))
    seen: list[str] = []
    for query in queries:
        if query and query not in seen:
            seen.append(query)
    return seen


def relevant(title: str, values: dict[str, Any], condition: dict[str, Any]) -> bool:
    wrestler = str(values.get("wrestler") or "")
    if wrestler and fuzz.partial_ratio(wrestler.lower(), title.lower()) < 85:
        return False
    if LOT_WORDS.search(title):
        return False
    graded_title = bool(GRADED_WORDS.search(title))
    if condition.get("type") == "graded":
        target = f"{condition.get('grader', '')} {condition.get('grade', '')}".strip()
        if not target or target.lower() not in title.lower():
            return False
    elif graded_title:
        return False
    year = values.get("year")
    if year and re.search(r"\b(19|20)\d{2}\b", title) and str(year) not in title:
        return False
    if values.get("autograph") and not re.search(r"\bAUTO", title, re.I):
        return False
    if not values.get("autograph") and re.search(r"\bAUTO(GRAPH)?\b", title, re.I):
        return False
    return True


def charm_price(value: float) -> float:
    candidate = math.floor(value) + 0.99
    if candidate > value:
        candidate -= 1
    return round(max(0.99, candidate), 2)


def summarize(comps: list[dict[str, Any]]) -> dict[str, Any]:
    sold = [c["price"] + (c.get("shipping") or 0) for c in comps if c["source"] == "ebay_sold" and c.get("included", True)]
    active = [c["price"] + (c.get("shipping") or 0) for c in comps if c["source"] == "ebay_active" and c.get("included", True)]

    def stats(values: list[float]) -> dict[str, Any] | None:
        if not values:
            return None
        ordered = sorted(values)
        q = (
            statistics.quantiles(ordered, n=4, method="inclusive")
            if len(ordered) >= 4
            else [ordered[0], statistics.median(ordered), ordered[-1]]
        )
        return {
            "count": len(ordered),
            "min": round(ordered[0], 2),
            "p25": round(q[0], 2),
            "median": round(statistics.median(ordered), 2),
            "p75": round(q[2], 2),
            "max": round(ordered[-1], 2),
        }

    sold_stats, active_stats = stats(sold), stats(active)
    suggested, basis = None, None
    if sold_stats and sold_stats["count"] >= 3:
        suggested, basis = charm_price(sold_stats["median"]), "median of sold comparables"
    elif active_stats and active_stats["count"] >= 3:
        suggested, basis = charm_price(active_stats["p25"]), "25th percentile of active listings"
    elif sold_stats:
        suggested, basis = charm_price(sold_stats["median"]), f"median of {sold_stats['count']} sold comparable(s)"
    elif active_stats:
        suggested, basis = charm_price(active_stats["min"]), "lowest matching active listing"
    return {"sold": sold_stats, "active": active_stats, "suggested_price": suggested, "basis": basis}


def drop_outliers(comps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark IQR outliers per source as excluded rather than deleting them."""
    for source in ("ebay_sold", "ebay_active"):
        group = [c for c in comps if c["source"] == source]
        prices = sorted(c["price"] for c in group)
        if len(prices) < 5:
            continue
        q1, _, q3 = statistics.quantiles(prices, n=4, method="inclusive")
        spread = q3 - q1
        low, high = q1 - 1.5 * spread, q3 + 1.5 * spread
        for comp in group:
            comp["included"] = low <= comp["price"] <= high
    return comps
