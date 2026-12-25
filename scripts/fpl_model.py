"""Two-stage FPL points model bundle (LightGBM), shared by training, weekly retrain and live prediction.

Per fixture row (features = fpl_features.FEATURES_V2):
  p_play   P(minutes > 0)            binary
  p60      P(minutes >= 60)          binary (clipped to <= p_play)
  pts60    E[points | minutes >= 60] regression on rows with 60+ minutes
  ptssub   E[points | 1-59 minutes]  regression on rows with 1-59 minutes
  xp       = p60 * pts60 + (p_play - p60) * ptssub      (0 minutes -> 0 points)
Auxiliary (exported, not part of xp):
  p_start  P(starts)                 binary
  q10/q90  10th / 90th percentile of points (quantile regression on all rows) -> floor / ceiling

Holdout 2025-26 (train 2022-23..2024-25), player-GW MAE: single regressor v1 0.9719 -> two-stage
with last-GW minutes/starts 0.9513 (see models/fpl_points_meta.json -> validation).
Files: models/fpl_<part>.txt. Needs numpy + lightgbm only.
"""
from __future__ import annotations
from pathlib import Path

MAIN = ["p_play", "p60", "pts60", "ptssub"]
AUX = ["p_start", "q10", "q90"]
PARTS = MAIN + AUX
_BASE = dict(learning_rate=0.03, num_leaves=31, min_data_in_leaf=200, feature_fraction=0.8,
             bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0, verbose=-1, seed=7)
SPEC = {  # part: (params, rounds)
    "p_play": (dict(_BASE, objective="binary"), 700),
    "p60": (dict(_BASE, objective="binary"), 700),
    "pts60": (dict(_BASE, objective="regression"), 700),
    "ptssub": (dict(_BASE, objective="regression"), 350),
    "p_start": (dict(_BASE, objective="binary", learning_rate=0.06), 300),
    "q10": (dict(_BASE, objective="quantile", alpha=0.1, learning_rate=0.06), 300),
    "q90": (dict(_BASE, objective="quantile", alpha=0.9, learning_rate=0.06), 300),
}


def path(models_dir: Path, part: str) -> Path:
    return Path(models_dir) / f"fpl_{part}.txt"


def fit(X, y, minutes, starts, features, weight=None, parts=PARTS, log=None):
    """X: float32 array, y: points, minutes/starts: per-row targets. Returns {part: Booster}."""
    import numpy as np
    import lightgbm as lgb
    y = np.asarray(y, dtype=np.float64)
    mins = np.asarray(minutes, dtype=np.float64)
    w = None if weight is None else np.asarray(weight, dtype=np.float64)
    out = {}
    for part in parts:
        params, rounds = SPEC[part]
        if part == "p_play":
            k, t = slice(None), (mins > 0).astype(float)
        elif part == "p60":
            k, t = slice(None), (mins >= 60).astype(float)
        elif part == "p_start":
            k, t = slice(None), (np.asarray(starts) > 0).astype(float)
        elif part == "pts60":
            k = mins >= 60; t = y[k]
        elif part == "ptssub":
            k = (mins > 0) & (mins < 60); t = y[k]
        else:
            k, t = slice(None), y
        Xk = X[k]
        wk = None if w is None else w[k]
        out[part] = lgb.train(params, lgb.Dataset(Xk, t, weight=wk, feature_name=list(features)), rounds)
        if log:
            log(f"  fitted {part} on {Xk.shape[0]} rows")
    return out


def predict(bundle, X):
    """{part: array} for the parts present, plus 'xp' when all MAIN parts are present."""
    import numpy as np
    r = {p: np.asarray(b.predict(X), dtype=np.float64) for p, b in bundle.items()}
    if all(p in r for p in MAIN):
        r["p60"] = np.minimum(r["p60"], r["p_play"])
        r["pts60"] = np.maximum(r["pts60"], 0.0)
        r["ptssub"] = np.maximum(r["ptssub"], 0.0)
        r["xp"] = r["p60"] * r["pts60"] + (r["p_play"] - r["p60"]) * r["ptssub"]
    return r


def save(bundle, models_dir: Path):
    Path(models_dir).mkdir(parents=True, exist_ok=True)
    for p, b in bundle.items():
        b.save_model(str(path(models_dir, p)))


def load(models_dir: Path, parts=PARTS):
    """Loads the parts whose files exist."""
    import lightgbm as lgb
    return {p: lgb.Booster(model_file=str(path(models_dir, p))) for p in parts if path(models_dir, p).exists()}


def importance(bundle, features, part="pts60", n=12):
    b = bundle.get(part)
    if b is None:
        return []
    imp = sorted(zip(features, b.feature_importance("gain")), key=lambda x: -x[1])
    return [[k, round(float(v))] for k, v in imp[:n]]
