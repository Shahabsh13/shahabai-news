"""Train the FPL expected-points model offline.

Data: vaastav/Fantasy-Premier-League (public GitHub), data/<season>/gws/merged_gw.csv,
teams.csv and fixtures.csv. Every feature is something the live FPL API also gives us at
prediction time (see scripts/fpl_features.py).

Usage:
  pip install lightgbm pandas numpy
  python scripts/train_fpl_model.py                       # validate on last season, then fit on all
  python scripts/train_fpl_model.py --seasons 2022-23 2023-24 2024-25 2025-26 --holdout 2025-26

Writes the two-stage bundle models/fpl_<part>.txt (scripts/fpl_model.py) and
models/fpl_points_meta.json. PARAMS/ROUNDS below are the old single regressor (v1 features),
kept only as the --baseline comparison.
"""
from __future__ import annotations
import argparse, json, math, sys, time, urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import lightgbm as lgb

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fpl_model  # noqa: E402
from fpl_features import (FEATURES, FEATURES_V2, STATS,  # noqa: E402
                          player_gw_base, fixture_row, to_vector, _mean)

ROOT = Path(__file__).resolve().parent.parent
RAW = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{s}/{f}"
COLS = {"minutes": "minutes", "total_points": "total_points", "xg": "expected_goals",
        "xa": "expected_assists", "xgi": "expected_goal_involvements",
        "xgc": "expected_goals_conceded", "bonus": "bonus", "bps": "bps", "ict": "ict_index",
        "starts": "starts", "dc": "defensive_contribution"}
PARAMS = dict(objective="regression", learning_rate=0.03, num_leaves=31, min_data_in_leaf=200,
              feature_fraction=0.8, bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0,
              verbose=-1, seed=7)
ROUNDS = 700


def fetch(cache: Path, season: str, f: str) -> Path:
    p = cache / season / f
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(RAW.format(s=season, f=f), p)
    return p


def season_rows(cache: Path, season: str):
    teams = pd.read_csv(fetch(cache, season, "teams.csv"))
    fx = pd.read_csv(fetch(cache, season, "fixtures.csv"))
    gw = pd.read_csv(fetch(cache, season, "gws/merged_gw.csv"), low_memory=False)
    return rows_from_frames(season, teams, fx, gw)


def rows_from_frames(season: str, teams, fx, gw):
    """Feature rows from merged_gw-shaped frames (vaastav CSVs, or the live-API rebuild in
    scripts/fpl_current_season.py). Only information from GWs < t enters a row for GW t.
    Rows carry FEATURES_V2; meta = (season, element, gw, xP, form4, minutes_r6, minutes, starts)."""
    gw = gw[gw["position"].isin(["GK", "DEF", "MID", "FWD"])].copy()
    name2id = dict(zip(teams["name"], teams["id"]))
    gw["team_id"] = gw["team"].map(name2id)
    if gw["team_id"].isna().any():
        bad = gw.loc[gw["team_id"].isna(), "team"].unique()
        raise SystemExit(f"{season}: unknown team names {bad}")
    for k, c in COLS.items():
        gw[k] = pd.to_numeric(gw[c], errors="coerce").fillna(0.0) if c in gw else 0.0
    rules25 = 1 if season >= "2025-26" else 0
    fxi = {int(r.id): (r.event, int(r.team_h), int(r.team_a), int(r.team_h_difficulty), int(r.team_a_difficulty))
           for r in fx.itertuples() if not (isinstance(r.event, float) and math.isnan(r.event))}
    nfix = defaultdict(int)  # (team, gw) -> fixtures
    for ev, h, a, _, _ in fxi.values():
        nfix[(h, int(ev))] += 1
        nfix[(a, int(ev))] += 1

    # per element per GW aggregates
    agg = gw.groupby(["element", "GW"])[list(COLS)].sum()
    hist = defaultdict(dict)
    for (el, g), r in agg.iterrows():
        hist[int(el)][int(g)] = r.to_dict()
    # team per-GW xG for / against (xGA = max player GW xGC in the team, same as live)
    pg = gw.groupby(["element", "GW", "team_id"])[["xg", "xgc"]].sum().reset_index()
    tg = pg.groupby(["team_id", "GW"]).agg(xg=("xg", "sum"), xga=("xgc", "max")).reset_index()
    tf = defaultdict(dict)
    for r in tg.itertuples():
        tf[int(r.team_id)][int(r.GW)] = (r.xg, r.xga, nfix.get((int(r.team_id), int(r.GW)), 1))
    # ownership percentile rank per GW
    sel = gw.groupby(["GW", "element"])["selected"].max().reset_index()
    sel["rank"] = sel.groupby("GW")["selected"].rank(pct=True)
    selr = {(int(r.GW), int(r.element)): r.rank for r in sel.itertuples()}

    X, y, meta = [], [], []
    for r in gw.itertuples():
        t = int(r.GW)
        if t < 2 or int(r.fixture) not in fxi:
            continue
        el, team = int(r.element), int(r.team_id)
        ev, h, a, hd, ad = fxi[int(r.fixture)]
        home = (h == team)
        opp = a if home else h
        H = hist[el]
        pts_s = sum(H[g]["total_points"] for g in H if g < t) / (t - 1)
        min_s = sum(H[g]["minutes"] for g in H if g < t) / (t - 1)
        base = player_gw_base(r.position, r.value / 10, selr.get((t, el), 0.5), H, t, pts_s, min_s,
                              rules25, nfix.get((team, t), 1))
        row = fixture_row(base, home, hd if home else ad, ad if home else hd, tf[team], tf[opp], t)
        X.append(to_vector(row, FEATURES_V2))
        y.append(float(r.total_points))
        meta.append((season, el, t, float(r.xP) if not pd.isna(r.xP) else 0.0, _mean(H, t, 4, "total_points"),
                     row["minutes_r6"], float(r.minutes), float(r.starts)))
    return X, y, meta


def evaluate(pred, y, meta):
    """MAE at player-GW level (double GW = sum of fixtures); baselines FPL xP (ep) and form."""
    d = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
    for p, t, m in zip(pred, y, meta):
        k = (m[1], m[2])
        e = d[k]
        e[0] += p; e[1] += t; e[2] = max(e[2], m[3]); e[3] += m[4]; e[4] = m[5]
    arr = np.array(list(d.values()))
    res = {}
    np.seterr(invalid="ignore", divide="ignore")  # corr of an all-zero xP column (live-API rows)
    for name, mask in (("all_players", np.ones(len(arr), bool)), ("regulars_min6>=45", arr[:, 4] >= 45)):
        a = arr[mask]
        res[name] = {"n": int(mask.sum()),
                     "mae_model": round(float(np.mean(np.abs(a[:, 0] - a[:, 1]))), 4),
                     "mae_fpl_xP": round(float(np.mean(np.abs(a[:, 2] - a[:, 1]))), 4),
                     "mae_form": round(float(np.mean(np.abs(a[:, 3] - a[:, 1]))), 4),
                     "rmse_model": round(float(np.sqrt(np.mean((a[:, 0] - a[:, 1]) ** 2))), 4),
                     "rmse_fpl_xP": round(float(np.sqrt(np.mean((a[:, 2] - a[:, 1]) ** 2))), 4),
                     "corr_model": round(float(np.corrcoef(a[:, 0], a[:, 1])[0, 1]), 4),
                     "corr_fpl_xP": round(float(np.corrcoef(a[:, 2], a[:, 1])[0, 1]), 4)}
    return res


def aux_metrics(r, y, meta):
    """Calibration of the classifiers and coverage of the quantiles at fixture-row level."""
    y = np.asarray(y, dtype=np.float64)
    mins = np.array([m[6] for m in meta]); st = np.array([m[7] for m in meta])
    out = {}
    for part, t in (("p_play", mins > 0), ("p60", mins >= 60), ("p_start", st > 0)):
        if part in r:
            p = np.clip(r[part], 1e-6, 1 - 1e-6); t = t.astype(float)
            out[part] = {"brier": round(float(np.mean((p - t) ** 2)), 4),
                         "logloss": round(float(-np.mean(t * np.log(p) + (1 - t) * np.log(1 - p))), 4),
                         "mean_pred": round(float(p.mean()), 4), "mean_true": round(float(t.mean()), 4)}
    for part, a in (("q10", 0.1), ("q90", 0.9)):
        if part in r:
            q = r[part]
            out[part] = {"share_y_below_q": round(float(np.mean(y < q)), 4),
                         "share_y_at_or_below_q": round(float(np.mean(y <= q)), 4),
                         "pinball": round(float(np.mean(np.maximum(a * (y - q), (a - 1) * (y - q)))), 4)}
    return out


def stack(data, seasons):
    X = np.array(sum((data[s][0] for s in seasons), []), dtype=np.float32)
    y = np.array(sum((data[s][1] for s in seasons), []), dtype=np.float32)
    m = sum((data[s][2] for s in seasons), [])
    return X, y, m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", nargs="+", default=["2022-23", "2023-24", "2024-25", "2025-26"])
    ap.add_argument("--holdout", default="2025-26")
    ap.add_argument("--cache", default=str(ROOT / ".fpl_cache"))
    ap.add_argument("--out", default=str(ROOT / "models"))
    ap.add_argument("--baseline", action="store_true", help="also score the old single regressor (v1 features)")
    a = ap.parse_args()
    cache = Path(a.cache)
    t0 = time.time()
    data = {s: season_rows(cache, s) for s in a.seasons}
    print(f"features built in {time.time()-t0:.0f}s:", {s: len(v[1]) for s, v in data.items()})

    report = {}
    if a.holdout in data:
        tr = [s for s in a.seasons if s != a.holdout]
        Xtr, ytr, mtr = stack(data, tr)
        Xh, yh, mh = stack(data, [a.holdout])
        b = fpl_model.fit(Xtr, ytr, [m[6] for m in mtr], [m[7] for m in mtr], FEATURES_V2, log=print)
        r = fpl_model.predict(b, Xh)
        report = {"train_seasons": tr, "holdout": a.holdout, "model": "two-stage v2",
                  **evaluate(r["xp"], yh, mh), "aux": aux_metrics(r, yh, mh)}
        if a.baseline:
            idx = [FEATURES_V2.index(f) for f in FEATURES]
            m1 = lgb.train(PARAMS, lgb.Dataset(Xtr[:, idx], ytr, feature_name=FEATURES), ROUNDS)
            report["baseline_single_regressor_v1"] = evaluate(m1.predict(Xh[:, idx]), yh, mh)
        print(json.dumps(report, indent=1))

    X, y, m = stack(data, a.seasons)
    bundle = fpl_model.fit(X, y, [r[6] for r in m], [r[7] for r in m], FEATURES_V2, log=print)
    out = Path(a.out)
    fpl_model.save(bundle, out)
    meta = {"model": "two-stage", "parts": fpl_model.PARTS, "features": FEATURES_V2, "trained_on": a.seasons,
            "rows": int(len(y)), "spec": {k: {"params": p, "rounds": n} for k, (p, n) in fpl_model.SPEC.items()},
            "validation": report, "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "top_features": fpl_model.importance(bundle, FEATURES_V2),
            "availability": AVAILABILITY_NOTE}
    (out / "fpl_points_meta.json").write_text(json.dumps(meta, indent=1))
    print("saved bundle", {p: f"{fpl_model.path(out, p).stat().st_size/1024:.0f} KB" for p in bundle},
          f"total {time.time()-t0:.0f}s")


AVAILABILITY_NOTE = ("Historical status/chance_of_playing/news are not in the training data (vaastav CSVs and "
                     "element-summary only have per-GW stats), so availability is applied after the model in "
                     "scripts/fpl_ai.py: p_play, p60, p_start and xp are multiplied by the FPL availability "
                     "factor (0 for u/n, 'expected back' date gate, chance_of_playing_next_round ramping +25%/GW). "
                     "Not calibrated on history.")


if __name__ == "__main__":
    main()
