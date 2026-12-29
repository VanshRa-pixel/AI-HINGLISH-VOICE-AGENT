"""Transparent Multi-Criteria Provider Ranking (MCPR) for Riley.

Scores real discovered providers using only verifiable fields returned by the
source (OpenStreetMap tags/coordinates or user-supplied CSV ratings) — never
fabricating missing ratings, prices, or specialties.

Composite scoring equations:
  1) OpenStreetMap providers (coordinates present, ratings absent):
       s_dist = exp(-distance_km / 4.0)
       s_meta = (I[address] + I[phone] + I[opening_hours] + I[website or specialty]) / 4
       s_rel  = 1.0 if verified_service_tag else (0.6 if query_match else 0.0)
       S_osm  = 0.72 * s_dist + 0.16 * s_meta + 0.12 * s_rel   (if query given)
              = 0.82 * s_dist + 0.18 * s_meta                  (no query)
     Distance retains primary weight so nearest providers stay ranked first while
     richer, verified listings break close ties transparently.

  2) CSV directory providers (source ratings present, coordinates absent):
       Bayesian-smoothed rating with global prior m=4.2, confidence weight c=0.5:
       r_bayes = (rating + c * m) / (1.0 + c)
       s_rat   = clamp((r_bayes - 1.0) / 4.0, 0, 1)
       S_csv   = s_rat   (tie-broken alphabetically)
"""
from __future__ import annotations

import math
from typing import Any


def score_osm_provider(item: dict[str, Any], *, has_query: bool = False) -> dict[str, Any]:
    dist = item.get("distance_km")
    if isinstance(dist, (int, float)) and dist >= 0:
        s_dist = math.exp(-float(dist) / 4.0)
    else:
        s_dist = 0.0

    meta_flags = [
        bool(item.get("address")),
        bool(item.get("phone")),
        bool(item.get("opening_hours")),
        bool(item.get("website") or item.get("specialty")),
    ]
    s_meta = sum(meta_flags) / 4.0

    if item.get("requested_service_verified_in_listing") or item.get("requested_specialty_verified_in_listing"):
        s_rel = 1.0
    elif item.get("query_match"):
        s_rel = 0.6
    else:
        s_rel = 0.0

    if has_query:
        total = 0.72 * s_dist + 0.16 * s_meta + 0.12 * s_rel
    else:
        total = 0.82 * s_dist + 0.18 * s_meta

    return {
        "ranking_score": round(total, 4),
        "ranking_breakdown": {
            "proximity": round(s_dist, 3),
            "metadata_completeness": round(s_meta, 3),
            "query_relevance": round(s_rel, 3),
            "rating_verified": False,
        },
    }


def score_csv_provider(item: dict[str, Any], *, prior_mean: float = 4.2, prior_weight: float = 0.5) -> dict[str, Any]:
    raw_rating = item.get("rating")
    if isinstance(raw_rating, (int, float)) and raw_rating > 0:
        r_bayes = (float(raw_rating) + prior_weight * prior_mean) / (1.0 + prior_weight)
        s_rat = max(0.0, min(1.0, (r_bayes - 1.0) / 4.0))
        verified = True
    else:
        r_bayes = 0.0
        s_rat = 0.0
        verified = False
    return {
        "ranking_score": round(s_rat, 4),
        "ranking_breakdown": {
            "bayesian_rating": round(r_bayes, 3),
            "raw_rating": raw_rating,
            "rating_verified": verified,
            "coordinates_available": False,
        },
    }
