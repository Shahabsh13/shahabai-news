"""Train the FPL expected-points model offline.

Data: vaastav/Fantasy-Premier-League (public GitHub), data/<season>/gws/merged_gw.csv,
teams.csv and fixtures.csv. Every feature is something the live FPL API also gives us at
prediction time (see scripts/fpl_features.py).

Usage:
  pip install lightgbm pandas numpy
  python scripts/train_fpl_model.py                       # validate on last season, then fit on all
  python scripts/train_fpl_model.py --seasons 2022-23 2023-24 2024-25 2025-26 --holdout 2025-26

Writes models/fpl_points.txt (LightGBM text model) and models/fpl_points_meta.json.
"""
from __future__ import annotations
import argparse, json, math, sys, time, urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import lightgbm as lgb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fpl_features import FEATURES, STATS, player_gw_base, fixture_row, to_vector, _mean  # noqa: E402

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
    scripts/fpl_current_season.py). Only information from GWs < t enters a row for GW t."""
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
        X.append(to_vector(row))
        y.append(float(r.total_points))
        meta.append((season, el, t, float(r.xP) if not pd.isna(r.xP) else 0.0, _mean(H, t, 4, "total_points"),
                     row["minutes_r6"]))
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", nargs="+", default=["2022-23", "2023-24", "2024-25", "2025-26"])
    ap.add_argument("--holdout", default="2025-26")
    ap.add_argument("--cache", default=str(ROOT / ".fpl_cache"))
    ap.add_argument("--out", default=str(ROOT / "models"))
    a = ap.parse_args()
    cache = Path(a.cache)
    t0 = time.time()
    data = {s: season_rows(cache, s) for s in a.seasons}
    print(f"features built in {time.time()-t0:.0f}s:", {s: len(v[1]) for s, v in data.items()})

    report = {}
    if a.holdout in data:
        tr = [s for s in a.seasons if s != a.holdout]
        Xtr = np.array(sum((data[s][0] for s in tr), []), dtype=np.float32)
        ytr = np.array(sum((data[s][1] for s in tr), []), dtype=np.float32)
        m = lgb.train(PARAMS, lgb.Dataset(Xtr, ytr, feature_name=FEATURES), ROUNDS)
        Xh, yh, mh = data[a.holdout]
        ph = m.predict(np.array(Xh, dtype=np.float32))
        report = {"train_seasons": tr, "holdout": a.holdout, **evaluate(ph, yh, mh)}
        print(json.dumps(report, indent=1))

    X = np.array(sum((data[s][0] for s in a.seasons), []), dtype=np.float32)
    y = np.array(sum((data[s][1] for s in a.seasons), []), dtype=np.float32)
    model = lgb.train(PARAMS, lgb.Dataset(X, y, feature_name=FEATURES), ROUNDS)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    model.save_model(str(out / "fpl_points.txt"))
    imp = sorted(zip(FEATURES, model.feature_importance("gain")), key=lambda x: -x[1])
    meta = {"features": FEATURES, "trained_on": a.seasons, "rows": int(len(y)), "rounds": ROUNDS,
            "params": PARAMS, "validation": report, "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "top_features": [[k, round(float(v))] for k, v in imp[:12]]}
    (out / "fpl_points_meta.json").write_text(json.dumps(meta, indent=1))
    print("saved", out / "fpl_points.txt", f"{(out / 'fpl_points.txt').stat().st_size/1024:.0f} KB",
          f"total {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
