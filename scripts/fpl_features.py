"""Shared feature builder for the FPL points model (used by training and live prediction).

Pure Python (no pandas) so the live run in GitHub Actions only needs lightgbm + pulp.

Inputs are always "per gameweek" aggregates, so a double gameweek counts as one GW and a
blank GW as zeros — identical in training (vaastav merged_gw.csv) and live (event/{gw}/live).
"""
from __future__ import annotations

STATS = ["minutes", "total_points", "xg", "xa", "xgi", "xgc", "bonus", "bps", "ict", "starts", "dc"]
POS_ID = {"GK": 1, "DEF": 2, "MID": 3, "FWD": 4}

FEATURES = (
    ["pos", "price", "sel_rank", "gw", "rules25", "nfix"]
    + [f"{s}_r3" for s in STATS]
    + [f"{s}_r6" for s in STATS]
    + ["pts_season", "min_season", "starts_rate6", "mins60_rate6", "pts_trend",
       "home", "fdr", "opp_fdr",
       "team_xg6", "team_xga6", "opp_xg6", "opp_xga6"]
)
# v2: last-GW minutes/starts (rotation signal for the two-stage minutes model)
FEATURES_V2 = FEATURES + ["minutes_r1", "starts_r1"]


def _mean(hist, t, n, key):
    s = 0.0
    for g in range(t - n, t):
        if g >= 1:
            h = hist.get(g)
            if h:
                v = h.get(key)
                if v is not None:
                    s += v
    return s / n


def _team_form(tf, t, n=6):
    """tf: {gw: (xg_for, xg_against, nfix)} -> mean per fixture over last n played GWs before t."""
    gws = sorted(g for g in tf if g < t and tf[g][2] > 0)[-n:]
    if not gws:
        return None, None
    nf = sum(tf[g][2] for g in gws)
    return sum(tf[g][0] for g in gws) / nf, sum(tf[g][1] for g in gws) / nf


def player_gw_base(pos, price, sel_rank, hist, t, pts_season, min_season, rules25, nfix):
    """Features that depend only on the player and the target GW t (not the fixture)."""
    row = {"pos": POS_ID[pos] if isinstance(pos, str) else pos, "price": price, "sel_rank": sel_rank,
           "gw": t, "rules25": rules25, "nfix": nfix,
           "pts_season": pts_season, "min_season": min_season}
    for s in STATS:
        r3 = _mean(hist, t, 3, s)
        r6 = _mean(hist, t, 6, s)
        if s == "dc" and not rules25:
            r3 = r6 = None  # defensive contribution scoring only exists from 2025-26
        row[f"{s}_r3"] = r3
        row[f"{s}_r6"] = r6
    row["minutes_r1"] = _mean(hist, t, 1, "minutes")
    row["starts_r1"] = _mean(hist, t, 1, "starts")
    played = [hist.get(g, {}) for g in range(t - 6, t) if g >= 1]
    row["starts_rate6"] = sum(1 for h in played if h.get("starts", 0) > 0) / 6
    row["mins60_rate6"] = sum(1 for h in played if h.get("minutes", 0) >= 60) / 6
    row["pts_trend"] = row["total_points_r3"] - row["total_points_r6"]
    return row


def fixture_row(base, home, fdr, opp_fdr, team_tf, opp_tf, t):
    row = dict(base)
    row["home"] = 1 if home else 0
    row["fdr"] = fdr
    row["opp_fdr"] = opp_fdr
    row["team_xg6"], row["team_xga6"] = _team_form(team_tf, t)
    row["opp_xg6"], row["opp_xga6"] = _team_form(opp_tf, t)
    return row


def to_vector(row, features=None):
    return [float("nan") if row.get(k) is None else float(row[k]) for k in (features or FEATURES)]

