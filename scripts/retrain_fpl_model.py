"""Weekly retrain of the FPL points model bundle (two-stage, scripts/fpl_model.py) with the
current season, behind a safety gate.

  python scripts/retrain_fpl_model.py --check   # stdlib only; prints/sets retrain=true|false
  python scripts/retrain_fpl_model.py [--force]

Trigger: latest finished + data_checked GW > meta["last_trained_gw"].
Data: vaastav seasons 2022-23..2025-26 (immutable CSVs) + current season rebuilt from the live
FPL API (scripts/fpl_current_season.py) with the same feature code; current-season rows get
sample_weight CUR_WEIGHT.
Gate: candidate (main parts p_play/p60/pts60/ptssub) trained WITHOUT the last 3 finished GWs is
compared with the deployed bundle on those GWs (player-GW MAE of xp). The deployed bundle (all
parts incl. p_start/q10/q90) is replaced by a refit on everything only if candidate MAE <=
deployed MAE + 0.01. The comparison is always written to
models/fpl_points_meta.json ("retrain" block + "last_trained_gw"); scripts/fpl_ai.py copies it
into data/fpl_ai.json -> model.
Note: the deployed model may have seen some of those 3 GWs in training (after an earlier
retrain), which biases the gate towards keeping it, i.e. conservative.
"""
from __future__ import annotations
import argparse, json, os, sys, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fpl_current_season import get, last_finished_gw  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
META = MODELS / "fpl_points_meta.json"
HIST_SEASONS = ["2022-23", "2023-24", "2024-25", "2025-26"]
CUR_WEIGHT = 2.5
RECENT = 3
TOL = 0.01
TZ = ZoneInfo("Asia/Tehran")


def load_meta():
    try:
        return json.loads(META.read_text())
    except Exception:
        return {}


def set_output(**kv):
    out = os.environ.get("GITHUB_OUTPUT")
    for k, v in kv.items():
        print(f"{k}={v}")
        if out:
            with open(out, "a") as f:
                f.write(f"{k}={v}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--cache", default=str(ROOT / ".fpl_cache"))
    a = ap.parse_args()
    t0 = time.time()
    bs = get("bootstrap-static/")
    last_gw = last_finished_gw(bs)
    meta = load_meta()
    prev_gw = int(meta.get("last_trained_gw") or 0)
    need = last_gw > prev_gw
    if a.check:
        set_output(retrain=str(need).lower(), last_gw=last_gw)
        return
    if not need and not a.force:
        print(f"no retrain: last finished GW {last_gw} <= last_trained_gw {prev_gw}")
        return

    import numpy as np
    import fpl_model
    from train_fpl_model import season_rows, rows_from_frames, evaluate, FEATURES_V2
    from fpl_current_season import build_frames

    cache = Path(a.cache)
    hist = {s: season_rows(cache, s) for s in HIST_SEASONS}
    season, last_gw, teams, fx, gw, st = build_frames(cache, bs=bs)
    Xc, yc, mc = rows_from_frames(season, teams, fx, gw)
    print(f"data in {time.time()-t0:.0f}s: hist {[len(v[1]) for v in hist.values()]}, "
          f"{season} rows {len(yc)} through GW{last_gw}, element-summary {st}")
    if not yc:
        raise SystemExit("no current-season rows")

    Xh = np.array(sum((v[0] for v in hist.values()), []), dtype=np.float32)
    yh = np.array(sum((v[1] for v in hist.values()), []), dtype=np.float32)
    mh = sum((v[2] for v in hist.values()), [])
    minh, sth = np.array([m[6] for m in mh]), np.array([m[7] for m in mh])
    minc, stc = np.array([m[6] for m in mc]), np.array([m[7] for m in mc])
    Xc = np.array(Xc, dtype=np.float32)
    yc = np.array(yc, dtype=np.float32)
    gwc = np.array([m[2] for m in mc])
    recent = list(range(last_gw - RECENT + 1, last_gw + 1))
    te = gwc >= recent[0]

    def fit(k, parts):
        X = np.vstack([Xh, Xc[k]]); y = np.concatenate([yh, yc[k]])
        w = np.concatenate([np.ones(len(yh)), np.full(int(k.sum()), CUR_WEIGHT)])
        b = fpl_model.fit(X, y, np.concatenate([minh, minc[k]]), np.concatenate([sth, stc[k]]), FEATURES_V2,
                          weight=w, parts=parts, log=print)
        return b, len(y)

    cand, _ = fit(~te, fpl_model.MAIN)
    mte = [m for m, k in zip(mc, te) if k]
    cand_mae = evaluate(fpl_model.predict(cand, Xc[te])["xp"], yc[te], mte)["all_players"]["mae_model"]
    prev_mae = None
    prev = fpl_model.load(MODELS, fpl_model.MAIN)
    if len(prev) == len(fpl_model.MAIN) and meta.get("features") == FEATURES_V2:
        prev_mae = evaluate(fpl_model.predict(prev, Xc[te])["xp"], yc[te], mte)["all_players"]["mae_model"]
    swap = prev_mae is None or cand_mae <= prev_mae + TOL
    print(f"recent GWs {recent}: candidate MAE {cand_mae} vs deployed {prev_mae} -> swap={swap}")

    now = datetime.now(TZ).isoformat(timespec="seconds")
    seasons = HIST_SEASONS + [season]
    rows = int(len(yh) + len(yc))
    if swap:
        final, rows = fit(np.ones(len(yc), bool), fpl_model.PARTS)
        fpl_model.save(final, MODELS)
        meta.update({"model": "two-stage", "parts": fpl_model.PARTS, "features": FEATURES_V2, "trained_on": seasons,
                     "rows": rows, "spec": {k: {"params": p, "rounds": n} for k, (p, n) in fpl_model.SPEC.items()},
                     "trained_at": now, "current_season": season, "current_season_through_gw": last_gw,
                     "current_season_rows": int(len(yc)), "current_season_weight": CUR_WEIGHT,
                     "top_features": fpl_model.importance(final, FEATURES_V2)})
        for k in ("rounds", "params"):
            meta.pop(k, None)
    meta["last_trained_gw"] = last_gw
    meta["retrain"] = {"trained_at": now, "last_trained_gw": last_gw, "seasons": seasons, "rows": rows,
                       "current_season_rows": int(len(yc)), "recent_gws": recent, "recent_n": int(te.sum()),
                       "recent_mae": cand_mae, "prev_mae": prev_mae, "tolerance": TOL, "swapped": bool(swap),
                       "gate_metric": "player-GW MAE of two-stage xp",
                       "source_current_season": "FPL API element-summary", "runtime_s": round(time.time() - t0)}
    META.write_text(json.dumps(meta, indent=1))
    print(f"done in {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
