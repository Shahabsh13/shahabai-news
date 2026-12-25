"""FPL "AI": points predictions, transfer optimizer, chip hints and mini-league rivals.

Runs after scripts/collect_fpl.py (reads data/fpl.json for the squad with pending transfers,
bank and free transfers) and writes data/fpl_ai.json. Needs: lightgbm, pulp (numpy via lightgbm).
Model: two-stage bundle models/fpl_<part>.txt (scripts/fpl_model.py), trained by
scripts/train_fpl_model.py and refreshed weekly by scripts/retrain_fpl_model.py.
"""
from __future__ import annotations
import json, math, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fpl_features import FEATURES_V2, player_gw_base, fixture_row, to_vector  # noqa: E402
import fpl_model  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FPL_JSON = ROOT / "data" / "fpl.json"
OUT = ROOT / "data" / "fpl_ai.json"
PRED_HIST = ROOT / "data" / "fpl_pred_history.json"   # {"gws": {"17": {"at": iso, "p": {id: pred}}}}, last PRED_KEEP GWs
PRED_KEEP = 6
MODELS = ROOT / "models"
META = ROOT / "models" / "fpl_points_meta.json"
API = "https://fantasy.premierleague.com/api/"
ENTRY_ID = 10441329
LEAGUE_ID = 1248707
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
SQUAD_N = {"GK": 2, "DEF": 5, "MID": 5, "FWD": 3}
XI_RANGE = {"GK": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}
HORIZON = 5
OPT_WEIGHTS = [1.0, 0.85, 0.7]
BENCH_W = 0.1
HIT = 4
CHIP_FA = {"wildcard": "وایلدکارت", "freehit": "فری‌هیت", "bboost": "بنچ بوست", "3xc": "کاپیتان سه‌برابر"}
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def get(path, tries=3):
    for i in range(tries):
        try:
            req = Request(API + path, headers={"User-Agent": "Mozilla/5.0 shahabai-news"})
            with urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5 * (i + 1))


def fnum(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def pmap(fn, items, workers=8):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


# ------------------------------------------------------------------ predictions
def availability(e, events_by_id, gws):
    """Playing-probability multiplier per horizon GW from status/chance/news."""
    st = e.get("status", "a")
    cop = e.get("chance_of_playing_next_round")
    if st in ("u", "n"):
        return [0.0] * len(gws)
    if st == "a" and cop is None:
        return [1.0] * len(gws)
    base = 1.0 if cop is None else cop / 100
    back = None
    m = re.search(r"[Ee]xpected back (\d{1,2}) ([A-Z][a-z]{2})", e.get("news") or "")
    if m and m.group(2) in MONTHS:
        now = datetime.now(timezone.utc)
        yr = now.year + (1 if MONTHS[m.group(2)] < now.month - 1 else 0)
        try:
            back = datetime(yr, MONTHS[m.group(2)], int(m.group(1)), tzinfo=timezone.utc)
        except ValueError:
            back = None
    out = []
    for k, g in enumerate(gws):
        if back is not None:
            dl = events_by_id.get(g, {}).get("deadline_time")
            dt = datetime.fromisoformat(dl.replace("Z", "+00:00")) if dl else None
            out.append(0.0 if dt and dt < back else 1.0)
        elif st == "s":
            out.append(base if k == 0 else 1.0)
        else:
            out.append(min(1.0, base + 0.25 * k))
    return out


def predict_all(bs, fixtures, lives, nxt, gws):
    import numpy as np
    els = bs["elements"]
    team_of = {e["id"]: e["team"] for e in els}
    ev_by = {e["id"]: e for e in bs["events"]}
    # per element per GW stats (live endpoint is already per-GW: double GW summed)
    hist = {e["id"]: {} for e in els}
    tf = {t["id"]: {} for t in bs["teams"]}
    nfix = {}
    for fx in fixtures:
        if fx.get("event"):
            for t in (fx["team_h"], fx["team_a"]):
                nfix[(t, fx["event"])] = nfix.get((t, fx["event"]), 0) + 1
    for g, live in lives.items():
        txg, txga = {}, {}
        for el in live.get("elements", []):
            s = el["stats"]
            h = {"minutes": s.get("minutes", 0), "total_points": s.get("total_points", 0),
                 "xg": fnum(s.get("expected_goals")), "xa": fnum(s.get("expected_assists")),
                 "xgi": fnum(s.get("expected_goal_involvements")), "xgc": fnum(s.get("expected_goals_conceded")),
                 "bonus": s.get("bonus", 0), "bps": s.get("bps", 0), "ict": fnum(s.get("ict_index")),
                 "starts": s.get("starts", 0), "dc": s.get("defensive_contribution", 0) or 0}
            if el["id"] in hist:
                hist[el["id"]][g] = h
                t = team_of[el["id"]]
                txg[t] = txg.get(t, 0) + h["xg"]
                txga[t] = max(txga.get(t, 0), h["xgc"])
        for t in tf:
            n = nfix.get((t, g), 0)
            if n:
                tf[t][g] = (txg.get(t, 0.0), txga.get(t, 0.0), n)
    # ownership percentile rank (average rank for ties), as in training
    sel = sorted((fnum(e["selected_by_percent"]), e["id"]) for e in els)
    rank, i = {}, 0
    while i < len(sel):
        j = i
        while j + 1 < len(sel) and sel[j + 1][0] == sel[i][0]:
            j += 1
        for k in range(i, j + 1):
            rank[sel[k][1]] = ((i + j) / 2 + 1) / len(sel)
        i = j + 1
    # fixtures per team per GW in the horizon
    tfx = {}
    for fx in fixtures:
        g = fx.get("event")
        if g in gws:
            tfx.setdefault((fx["team_h"], g), []).append((True, fx["team_h_difficulty"], fx["team_a_difficulty"], fx["team_a"]))
            tfx.setdefault((fx["team_a"], g), []).append((False, fx["team_a_difficulty"], fx["team_h_difficulty"], fx["team_h"]))
    rows, keys = [], []
    t = nxt
    for e in els:
        pos = POS[e["element_type"]]
        base = player_gw_base(pos, e["now_cost"] / 10, rank[e["id"]], hist[e["id"]], t,
                              e["total_points"] / max(t - 1, 1), e["minutes"] / max(t - 1, 1), 1, 1)
        for g in gws:
            fl = tfx.get((e["team"], g), [])
            for home, fdr, ofdr, opp in fl:
                b = dict(base, gw=g, nfix=len(fl))
                rows.append(to_vector(fixture_row(b, home, fdr, ofdr, tf[e["team"]], tf[opp], t), FEATURES_V2))
                keys.append((e["id"], g))
    bundle = fpl_model.load(MODELS)
    missing = [p for p in fpl_model.MAIN if p not in bundle]
    if missing:
        raise SystemExit(f"model parts missing: {missing}")
    r = fpl_model.predict(bundle, np.array(rows, dtype=np.float32)) if rows else {}
    # per (player, GW): sum fixtures; DGW floor/ceiling combine per-fixture spreads in quadrature
    agg = {}
    for i, k in enumerate(keys):
        a = agg.setdefault(k, {"xp": 0.0, "np": 1.0, "n60": 1.0, "ns": 1.0, "lo2": 0.0, "hi2": 0.0, "q": False})
        xp = max(0.0, float(r["xp"][i]))
        a["xp"] += xp
        a["np"] *= 1 - float(r["p_play"][i])
        a["n60"] *= 1 - float(r["p60"][i])
        if "p_start" in r:
            a["ns"] *= 1 - float(r["p_start"][i])
        if "q10" in r and "q90" in r:
            a["q"] = True
            a["lo2"] += max(0.0, xp - float(r["q10"][i])) ** 2
            a["hi2"] += max(0.0, float(r["q90"][i]) - xp) ** 2
    pred, extra = {}, {}
    for e in els:
        av = availability(e, ev_by, gws)
        pr, fl, ce, ps, p6, pp = [], [], [], [], [], []
        for g, a in zip(gws, av):
            x = agg.get((e["id"], g))
            if not x:
                pr.append(0.0); fl.append(0.0); ce.append(0.0); ps.append(0.0); p6.append(0.0); pp.append(0.0)
                continue
            m = x["xp"]
            lo = max(0.0, m - math.sqrt(x["lo2"])) if x["q"] else None
            hi = m + math.sqrt(x["hi2"]) if x["q"] else None
            if x["q"] and a < 1.0:
                lo, hi = _avail_quantiles(lo, hi, a)
            pr.append(round(m * a, 2))
            pp.append(round((1 - x["np"]) * a, 3))
            p6.append(round((1 - x["n60"]) * a, 3))
            ps.append(round((1 - x["ns"]) * a, 3) if "p_start" in r else None)
            fl.append(None if lo is None else round(min(lo, m * a), 1))
            ce.append(None if hi is None else round(max(hi, m * a), 1))
        pred[e["id"]] = pr
        extra[e["id"]] = {"floor_gw": fl, "ceiling_gw": ce, "p_start_gw": ps, "p_60_gw": p6, "p_play_gw": pp}
    return pred, extra, len(rows)


def _avail_quantiles(lo, hi, a):
    """p10/p90 after an availability factor a (prob. the player is available at all): mixture of a
    point mass at 0 (1-a) and the model's distribution (a). Uses linear interpolation between the
    model's p10 and p90 for the needed level; approximate."""
    if a <= 0.1:
        return 0.0, 0.0
    lo2 = 0.0 if (1 - a) >= 0.1 else lo
    lvl = 1 - 0.1 / a     # level of the model distribution that is the mixture's p90
    hi2 = lo if lvl <= 0.1 else lo + (hi - lo) * (lvl - 0.1) / 0.8
    return lo2, hi2


EXTRA_KEYS = ("p_start", "p_60", "p_play", "floor", "ceiling", "floor_gw", "ceiling_gw", "p_start_gw")


def _extra_fields(x):
    """Added (backward-compatible) per-player fields; scalars are for the next GW (gws[0])."""
    f = lambda k: x[k][0] if x[k] else None
    return {"p_start": f("p_start_gw"), "p_60": f("p_60_gw"), "p_play": f("p_play_gw"),
            "floor": f("floor_gw"), "ceiling": f("ceiling_gw"),
            "floor_gw": x["floor_gw"], "ceiling_gw": x["ceiling_gw"], "p_start_gw": x["p_start_gw"]}


def price_moves(bs):
    """Estimate of tonight's price change per player (heuristic, not FPL's formula): net transfers this GW
    (transfers_in_event - transfers_out_event) against a threshold that grows with ownership
    (owners = selected_by_percent x total_players). A change already made this GW (cost_change_event)
    raises the bar for another one the same way. Returns {id: (dir, progress)}; dir 1 rise / -1 fall / 0,
    progress = |net| / threshold (1 = at the line), 2 dp."""
    total = fnum(bs.get("total_players")) or 1e7
    out = {}
    for e in bs["elements"]:
        net = fnum(e.get("transfers_in_event")) - fnum(e.get("transfers_out_event"))
        owners = fnum(e.get("selected_by_percent")) / 100 * total
        cc = fnum(e.get("cost_change_event"))
        if net >= 0:
            thr = max(total * 0.0012, owners * 0.06) * (1 + max(0.0, cc))
        else:
            thr = max(total * 0.0008, owners * 0.035) * (1 + max(0.0, -cc))
        if e.get("status") in ("i", "s", "u", "n") and net > 0:
            thr *= 1.5   # flagged players rise less readily
        prog = abs(net) / thr if thr else 0.0
        d = (1 if net > 0 else -1) if prog >= 1 else 0
        out[e["id"]] = (d, round(min(prog, 9.99), 2))
    return out


def save_pred_history(nxt_id, allp):
    """Snapshot of next-GW predictions (id -> pred[0], 2 dp; zeros dropped), overwritten each run until the
    deadline moves next_gw on, so the kept copy is the last pre-deadline one. Keeps the last PRED_KEEP GWs."""
    try:
        h = json.loads(PRED_HIST.read_text(encoding="utf-8"))
        if not isinstance(h.get("gws"), dict):
            raise ValueError
    except Exception:
        h = {"gws": {}}
    h["gws"][str(nxt_id)] = {"at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                             "p": {str(p["id"]): round(p["pred"][0], 2) for p in allp if p["pred"] and p["pred"][0] > 0}}
    keep = sorted(h["gws"], key=int)[-PRED_KEEP:]
    h["gws"] = {k: h["gws"][k] for k in keep}
    h["note"] = "last pre-deadline fpl_ai.py prediction (expected points incl. availability) per player for each GW"
    PRED_HIST.write_text(json.dumps(h, separators=(",", ":")) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ lineup helpers
def best_xi(players, key):
    """players: list of dicts with pos and key(p) -> score. Returns (score, xi, formation, bench)."""
    by = {k: sorted([p for p in players if p["pos"] == k], key=lambda p: -key(p)) for k in SQUAD_N}
    best = None
    for d in range(3, 6):
        for m in range(2, 6):
            f = 10 - d - m
            if not 1 <= f <= 3 or len(by["GK"]) < 1 or len(by["DEF"]) < d or len(by["MID"]) < m or len(by["FWD"]) < f:
                continue
            xi = by["GK"][:1] + by["DEF"][:d] + by["MID"][:m] + by["FWD"][:f]
            s = sum(key(p) for p in xi)
            if best is None or s > best[0]:
                bench_gk = by["GK"][1:2]
                bench_out = sorted(by["DEF"][d:] + by["MID"][m:] + by["FWD"][f:], key=lambda p: -key(p))
                best = (s, xi, f"{d}-{m}-{f}", bench_gk + bench_out)
    return best


def lineup(players, gi=0):
    """Best XI + captain/vice + bench order for horizon GW index gi."""
    k = lambda p: p["pred"][gi]
    s, xi, form, bench = best_xi(players, k)
    caps = sorted(xi, key=lambda p: -k(p))
    exp = s + (k(caps[0]) if caps else 0)
    nm = lambda p: {"id": p["id"], "name": p["name"], "team": p["team"], "pos": p["pos"], "pred": round(k(p), 2)}
    return {"formation": form, "xi": [nm(p) for p in xi], "captain": nm(caps[0]), "vice": nm(caps[1]),
            "bench": [nm(p) for p in bench], "exp_points": round(exp, 2)}


# ------------------------------------------------------------------ optimizer
def optimize(cands, squad_ids, sell, bank, weights, k=None, max_k=None):
    """MILP: choose 15 + XI + captain per GW. k = exact transfers (None = unlimited, e.g. wildcard)."""
    import pulp
    G = range(len(weights))
    P = pulp.LpProblem("fpl", pulp.LpMaximize)
    x = {p["id"]: pulp.LpVariable(f"x{p['id']}", cat="Binary") for p in cands}
    s = {(p["id"], g): pulp.LpVariable(f"s{p['id']}_{g}", cat="Binary") for p in cands for g in G}
    c = {(p["id"], g): pulp.LpVariable(f"c{p['id']}_{g}", cat="Binary") for p in cands for g in G}
    P += pulp.lpSum(weights[g] * p["pred"][g] * (s[p["id"], g] + c[p["id"], g] + BENCH_W * (x[p["id"]] - s[p["id"], g]))
                    for p in cands for g in G)
    for pos, n in SQUAD_N.items():
        P += pulp.lpSum(x[p["id"]] for p in cands if p["pos"] == pos) == n
    for t in {p["team"] for p in cands}:
        P += pulp.lpSum(x[p["id"]] for p in cands if p["team"] == t) <= 3
    P += (pulp.lpSum(p["cost"] * x[p["id"]] for p in cands if p["id"] not in squad_ids)
          <= bank + pulp.lpSum(sell[p["id"]] * (1 - x[p["id"]]) for p in cands if p["id"] in squad_ids))
    n_in = pulp.lpSum(x[p["id"]] for p in cands if p["id"] not in squad_ids)
    if k is not None:
        P += n_in == k
    for g in G:
        P += pulp.lpSum(s[p["id"], g] for p in cands) == 11
        P += pulp.lpSum(c[p["id"], g] for p in cands) == 1
        for pos, (lo, hi) in XI_RANGE.items():
            q = pulp.lpSum(s[p["id"], g] for p in cands if p["pos"] == pos)
            P += q >= lo
            P += q <= hi
        for p in cands:
            P += s[p["id"], g] <= x[p["id"]]
            P += c[p["id"], g] <= s[p["id"], g]
    P.solve(pulp.PULP_CBC_CMD(msg=0, timeLimit=60))
    if pulp.LpStatus[P.status] != "Optimal":
        return None
    chosen = {pid for pid, v in x.items() if v.value() > 0.5}
    xi_w = sum(weights[g] * p["pred"][g] * (s[p["id"], g].value() + c[p["id"], g].value())
               for p in cands for g in G if p["id"] in chosen)
    return {"squad": chosen, "objective": pulp.value(P.objective), "xi_weighted": xi_w}


# ------------------------------------------------------------------ main
def main():
    t0 = time.time()
    fpl = json.loads(FPL_JSON.read_text(encoding="utf-8"))
    bs = get("bootstrap-static/")
    fixtures = get("fixtures/")
    events = bs["events"]
    ev_by = {e["id"]: e for e in events}
    cur = next((e for e in events if e["is_current"]), None)
    nxt = next((e for e in events if e["is_next"]), None)
    if not nxt:
        raise SystemExit("no next gameweek (season over?)")
    nxt_id = nxt["id"]
    cur_id = cur["id"] if cur else nxt_id - 1
    gws = [g for g in range(nxt_id, nxt_id + HORIZON) if g <= 38]
    past = [g for g in range(max(1, nxt_id - 8), nxt_id) if g in ev_by]
    lives = dict(zip(past, pmap(lambda g: get(f"event/{g}/live/"), past)))
    pred, extra, nrows = predict_all(bs, fixtures, lives, nxt_id, gws)
    teams = {t["id"]: t["short_name"] for t in bs["teams"]}
    els = {e["id"]: e for e in bs["elements"]}

    def pinfo(pid):
        e = els[pid]
        return {"id": pid, "name": e["web_name"], "team": teams[e["team"]], "team_id": e["team"],
                "pos": POS[e["element_type"]], "price": e["now_cost"] / 10, "cost": e["now_cost"],
                "own": fnum(e["selected_by_percent"]), "pred": pred[pid], "ep_next": fnum(e["ep_next"]),
                **_extra_fields(extra[pid])}

    allp = [pinfo(pid) for pid in els]
    w = OPT_WEIGHTS[:len(gws)]
    for p in allp:
        p["total5"] = round(sum(p["pred"]), 2)
        p["score3"] = sum(a * b for a, b in zip(w, p["pred"]))
    by_id = {p["id"]: p for p in allp}
    out = {"generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
           "current_gw": cur_id, "next_gw": nxt_id, "deadline": nxt["deadline_time"], "gws": gws}
    try:
        meta = json.loads(META.read_text())
        v = meta.get("validation", {})
        out["model"] = {"type": "LightGBM", "structure": "two-stage: P(play), P(60+) x points-given-minutes; "
                        "quantile p10/p90 for floor/ceiling", "parts": meta.get("parts"),
                        "trained_on": meta.get("trained_on"), "trained_at": meta.get("trained_at"),
                        "holdout": v.get("holdout"), "holdout_mae": v.get("all_players", {}).get("mae_model"),
                        "holdout_mae_fpl_xP": v.get("all_players", {}).get("mae_fpl_xP"),
                        "holdout_mae_form": v.get("all_players", {}).get("mae_form"),
                        "holdout_mae_prev_model": v.get("baseline_single_regressor_v1", {}).get("all_players", {}).get("mae_model"),
                        "holdout_rmse": v.get("all_players", {}).get("rmse_model"),
                        "holdout_q90_coverage": v.get("aux", {}).get("q90", {}).get("share_y_at_or_below_q"),
                        "rows_predicted": nrows}
        rt = meta.get("retrain")
        if rt:
            out["model"].update({k: rt.get(k) for k in ("trained_at", "last_trained_gw", "seasons", "rows",
                                                         "recent_gws", "recent_mae", "prev_mae", "swapped")})
            out["model"]["model_trained_at"] = meta.get("trained_at")
    except Exception:
        out["model"] = {"type": "LightGBM", "rows_predicted": nrows}
    try:
        pm = price_moves(bs)
    except Exception:
        pm = {}
    out["rules"] = {"max_ft": 1 + int((bs.get("game_settings") or {}).get("max_extra_free_transfers", 4)),
                    "hit": HIT, "total_players": bs.get("total_players")}
    out["players"] = [{"id": p["id"], "name": p["name"], "team": p["team"], "pos": p["pos"], "price": p["price"],
                       "own": p["own"], "pred": p["pred"], "total5": round(p["total5"], 1),
                       **{k: p[k] for k in EXTRA_KEYS},
                       **({"pc": pm[p["id"]][0], "pc_p": pm[p["id"]][1]} if p["id"] in pm else {})}
                      for p in sorted(allp, key=lambda p: -p["total5"])]
    try:
        save_pred_history(nxt_id, allp)
    except Exception as ex:
        print("pred history failed:", ex)

    # ---------------- my team
    try:
        out["my_team"], squad, sell, bank, ft_left = my_team(fpl, by_id, allp, els, gws, w)
    except Exception as ex:
        out["my_team"] = {"error": f"my_team failed: {ex}"}
        squad = None
    if squad:
        try:
            out["optimizer"] = run_optimizer(allp, squad, sell, bank, ft_left, by_id, gws, w)
        except Exception as ex:
            out["optimizer"] = {"error": f"optimizer failed: {ex}"}
        try:
            out["chips"] = chip_hints(bs, fpl, squad, allp, sell, bank, by_id, gws, w, out.get("optimizer", {}))
        except Exception as ex:
            out["chips"] = {"error": f"chips failed: {ex}"}
    try:
        out["league"] = league(cur_id, by_id, {p["id"] for p in squad} if squad else set())
    except Exception as ex:
        out["league"] = {"error": f"league failed: {ex}"}
    out["runtime_s"] = round(time.time() - t0, 1)
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"FPL AI: {len(allp)} players, GWs {gws}, {out['runtime_s']}s")


def my_team(fpl, by_id, allp, els, gws, w):
    squad = [dict(by_id[p["id"]]) for p in fpl["squad"]]
    bank = round(fpl.get("bank", 0) * 10)
    ft = (fpl.get("analysis", {}).get("suggestions", {}).get("free_transfers") or {}).get("left")
    ft_left = 1 if ft is None else ft
    # selling prices: purchase price (latest transfer in) else start-GW value; 50% sell-on of profit
    try:
        trs = get(f"entry/{ENTRY_ID}/transfers/")
    except Exception:
        trs = []
    started = (get(f"entry/{ENTRY_ID}/") or {}).get("started_event") or 1
    sell, known = {}, {}

    def sp(p):
        buy = next((t["element_in_cost"] for t in trs if t["element_in"] == p["id"]), None)
        if buy is None:
            try:
                h = get(f"element-summary/{p['id']}/")["history"]
                r = next((x for x in h if x["round"] >= started), None)
                buy = r["value"] if r else None
            except Exception:
                buy = None
        now = p["cost"]
        if buy is None:
            return p["id"], now, False
        return p["id"], (buy + (now - buy) // 2 if now > buy else now), True

    for pid, v, kn in pmap(sp, squad):
        sell[pid], known[pid] = v, kn
    tc = {}
    for p in squad:
        tc[p["team"]] = tc.get(p["team"], 0) + 1
    owned = {p["id"] for p in squad}
    players = [{"id": p["id"], "name": p["name"], "team": p["team"], "pos": p["pos"], "price": p["price"],
                "sell_price": sell[p["id"]] / 10, "sell_price_known": known[p["id"]],
                "pred": p["pred"], "total5": p["total5"], "score3": round(p["score3"], 2),
                "ep_next": p["ep_next"], "own": p["own"], **{k: p[k] for k in EXTRA_KEYS}} for p in squad]
    positions = {}
    for pos in SQUAD_N:
        mine = sorted([p for p in squad if p["pos"] == pos], key=lambda p: -p["score3"])
        weak = mine[-1]
        budget = sell[weak["id"]] + bank
        ups = []
        for c in sorted([c for c in allp if c["pos"] == pos and c["id"] not in owned], key=lambda c: -c["score3"]):
            if c["cost"] > budget or tc.get(c["team"], 0) - (1 if c["team"] == weak["team"] else 0) >= 3:
                continue
            ups.append({"id": c["id"], "name": c["name"], "team": c["team"], "price": c["price"],
                        "pred": c["pred"], "total5": c["total5"], "gain3": round(c["score3"] - weak["score3"], 2)})
            if len(ups) == 3:
                break
        positions[pos] = {"order": [p["name"] for p in mine],
                          "pred3_sum": round(sum(p["score3"] for p in mine), 2),
                          "weakest": {"id": weak["id"], "name": weak["name"], "team": weak["team"],
                                      "score3": round(weak["score3"], 2), "sell_price": sell[weak["id"]] / 10},
                          "upgrades": ups,
                          "note_fa": (f"ضعیف‌ترین حلقه: {weak['name']}؛ بهترین جایگزین در بودجه: {ups[0]['name']} "
                                      f"(+{ups[0]['gain3']} امتیاز وزنی در ۳ هفته)") if ups and ups[0]["gain3"] > 0
                          else f"ضعیف‌ترین حلقه: {weak['name']}؛ جایگزین بهتری در بودجه نیست"}
    mt = {"entry_id": ENTRY_ID, "bank": bank / 10, "free_transfers": ft_left, "players": players,
          "positions": positions, "lineup_next": lineup(squad, 0)}
    return mt, squad, sell, bank, ft_left


def _moves(chosen, squad, by_id, sell):
    ids = {p["id"] for p in squad}
    order = lambda p: (list(SQUAD_N).index(p["pos"]), p["id"])   # deterministic; the site's JS port pairs the same way
    outs = sorted([by_id[i] for i in ids - chosen], key=order)
    ins = sorted([by_id[i] for i in chosen - ids], key=order)
    mv = []
    for o in outs:   # pair by position
        i = next((x for x in ins if x["pos"] == o["pos"]), None)
        if i:
            ins.remove(i)
        mv.append({"out": o["name"], "out_team": o["team"], "out_id": o["id"], "sell_price": sell[o["id"]] / 10,
                   "in": i["name"] if i else None, "in_team": i["team"] if i else None, "in_id": i["id"] if i else None,
                   "in_price": i["price"] if i else None,
                   "gain3": round(i["score3"] - o["score3"], 2) if i else None})
    return mv


def run_optimizer(allp, squad, sell, bank, ft_left, by_id, gws, w):
    ids = {p["id"] for p in squad}
    cands = [p for p in allp if p["id"] in ids or (p["score3"] > 1.0)]
    # keep the problem small: top 40 per position + current squad
    keep = set(ids)
    for pos in SQUAD_N:
        keep |= {p["id"] for p in sorted([p for p in cands if p["pos"] == pos], key=lambda p: -p["score3"])[:40]}
    cands = [dict(p, pred=p["pred"][:len(w)]) for p in allp if p["id"] in keep]
    ks = sorted({0, 1, 2, ft_left + 1} if ft_left < 2 else {0, 1, 2, 3})
    plans = []
    for k in ks:
        r = optimize(cands, ids, sell, bank, w, k=k)
        if not r:
            continue
        hits = max(0, k - ft_left)
        spent = sum(by_id[i]["cost"] for i in r["squad"] - ids) - sum(sell[i] for i in ids - r["squad"])
        plans.append({"transfers": k, "hits": hits, "hit_cost": HIT * hits,
                      "moves": _moves(r["squad"], squad, by_id, sell),
                      "exp_points_weighted": round(r["xi_weighted"], 2),
                      "net_weighted": round(r["xi_weighted"] - HIT * hits, 2),
                      "bank_after": round((bank - spent) / 10, 1), "_squad": r["squad"]})
    base = next(p for p in plans if p["transfers"] == 0)
    for p in plans:
        p["gain_vs_roll"] = round(p["net_weighted"] - base["net_weighted"], 2)
    free = [p for p in plans if p["hits"] == 0]
    best_free = max(free, key=lambda p: p["net_weighted"])
    rec = best_free
    for p in plans:
        if p["hits"] and p["exp_points_weighted"] - best_free["exp_points_weighted"] > HIT * p["hits"] and \
                p["net_weighted"] > rec["net_weighted"]:
            rec = p
    # rolling a FT has value (~1.5 pts); only spend one for a real gain
    one = next((p for p in plans if p["transfers"] == 1), None)
    if rec["transfers"] >= 1 and rec["gain_vs_roll"] < 1.5 and ft_left < 5:
        rec = base
        why = "سود انتقال کمتر از ۱٫۵ امتیاز است؛ انتقال رایگان را ذخیره کن"
    elif rec["transfers"] == 0:
        why = "هیچ انتقالی سود معناداری ندارد؛ انتقال رایگان را ذخیره کن"
    else:
        why = (f"{rec['transfers']} انتقال" + (f" با {rec['hit_cost']}- امتیاز جریمه" if rec["hits"] else " رایگان")
               + f"؛ سود خالص پیش‌بینی‌شده {rec['gain_vs_roll']} امتیاز (وزنی، {len(w)} هفته)")
    # the lineup is for the no-hit plan: the site defaults to it and lets the user pick another plan (lineup rebuilt on the device)
    lu_plan = best_free if rec["hits"] else rec
    new_squad = [by_id[i] for i in lu_plan["_squad"]]
    res = {"horizon": gws[:len(w)], "weights": w, "free_transfers": ft_left, "bank": bank / 10,
           "plans": [{k: v for k, v in p.items() if k != "_squad"} for p in plans],
           "recommended": {"transfers": rec["transfers"], "hits": rec["hits"], "moves": rec["moves"],
                           "gain_vs_roll": rec["gain_vs_roll"], "reason_fa": why},
           "next_gw_lineup": lineup(new_squad, 0),
           "lineup_plan": {"transfers": lu_plan["transfers"], "hits": lu_plan["hits"]}}
    if rec["hits"]:
        res["recommended"]["net_vs_best_free"] = round(rec["net_weighted"] - best_free["net_weighted"], 2)
        res["safe_alternative"] = {"transfers": best_free["transfers"], "moves": best_free["moves"],
                                   "gain_vs_roll": best_free["gain_vs_roll"],
                                   "note_fa": "بدون جریمه؛ اگر به پیش‌بینی مدل کاملاً مطمئن نیستی این برنامه کم‌ریسک‌تر است"}
    if one:
        res["best_single"] = one["moves"][0] if one["moves"] else None
    res["_rec_squad"] = rec["_squad"]
    return res


def chip_hints(bs, fpl, squad, allp, sell, bank, by_id, gws, w, opt):
    hist = get(f"entry/{ENTRY_ID}/history/")
    used = [(c["name"], c["event"]) for c in hist.get("chips", [])]
    nxt = gws[0]
    avail = []
    for c in bs.get("chips", []):
        if c["start_event"] <= nxt <= c["stop_event"] and not any(
                n == c["name"] and c["start_event"] <= ev <= c["stop_event"] for n, ev in used):
            avail.append({"name": c["name"], "name_fa": CHIP_FA.get(c["name"], c["name"]), "expires_gw": c["stop_event"]})
    names = {a["name"] for a in avail}
    rec_ids = opt.pop("_rec_squad", None) or {p["id"] for p in squad}
    team = [by_id[i] for i in rec_ids]
    hints = []
    if "bboost" in names:
        vals = []
        for gi, g in enumerate(gws):
            lu = lineup(team, gi)
            vals.append((round(sum(b["pred"] for b in lu["bench"]), 2), g))
        v, g = max(vals)
        hints.append({"chip": "bboost", "best_gw": g, "value": v, "worth": v >= 12,
                      "by_gw": [{"gw": gg, "bench_pts": vv} for vv, gg in vals],
                      "note_fa": f"بهترین هفته برای بنچ بوست: {g} (نیمکت ≈ {v} امتیاز)" + ("" if v >= 12 else "؛ فعلاً ارزشش را ندارد (زیر ۱۲)")})
    if "3xc" in names:
        vals = []
        for gi, g in enumerate(gws):
            top = max(team, key=lambda p: p["pred"][gi])
            vals.append((round(top["pred"][gi], 2), g, top["name"]))
        v, g, n = max(vals)
        hints.append({"chip": "3xc", "best_gw": g, "player": n, "value": v, "worth": v >= 9,
                      "note_fa": f"کاپیتان سه‌برابر: بهترین گزینه {n} در هفته {g} (≈{v} امتیاز)" + ("" if v >= 9 else "؛ صبر کن تا هفته دوبل یا بازی خیلی آسان")})
    if "wildcard" in names or "freehit" in names:
        ids = {p["id"] for p in squad}
        keep = set(ids)
        for pos in SQUAD_N:
            keep |= {p["id"] for p in sorted([p for p in allp if p["pos"] == pos], key=lambda p: -p["score3"])[:40]}
        cands = [dict(p, pred=p["pred"][:len(w)]) for p in allp if p["id"] in keep]
        best_ft = max((p["net_weighted"] for p in opt.get("plans", []) if p["hits"] == 0), default=None)
        if "wildcard" in names and best_ft is not None:
            r = optimize(cands, ids, sell, bank, w, k=None)
            if r:
                gain = round(r["xi_weighted"] - best_ft, 2)
                wc = next(a for a in avail if a["name"] == "wildcard")
                hints.append({"chip": "wildcard", "gain3": gain, "worth": gain >= 15, "transfers": len(r["squad"] - ids),
                              "squad": sorted(r["squad"]),   # the chip's 15 (ids); the site shows its lineup when the chip is tapped
                              "expires_gw": wc["expires_gw"],
                              "note_fa": f"وایلدکارت نسبت به بهترین برنامه با انتقال رایگان ≈ {gain} امتیاز وزنی در ۳ هفته سود دارد"
                              + ("؛ ارزش استفاده دارد" if gain >= 15 else "؛ فعلاً لازم نیست")
                              + (f" (تا هفته {wc['expires_gw']} منقضی می‌شود)" if wc["expires_gw"] - gws[0] <= 6 else "")})
        if "freehit" in names:
            cur = lineup(team, 0)["exp_points"]
            c1 = [dict(p, pred=[by_id[p["id"]]["pred"][0]]) for p in cands]
            r = optimize(c1, ids, sell, bank, [1.0], k=None)
            if r:
                gain = round(r["xi_weighted"] - cur, 2)
                hints.append({"chip": "freehit", "gw": gws[0], "gain": gain, "worth": gain >= 15, "squad": sorted(r["squad"]),
                              "note_fa": f"فری‌هیت در هفته {gws[0]} ≈ {gain} امتیاز بیشتر"
                              + ("؛ ارزشش را دارد" if gain >= 15 else "؛ برای هفته بلنک/دوبل نگهش دار")})
    soon = [a for a in avail if a["expires_gw"] - nxt <= 5]
    return {"available": avail, "hints": hints,
            "expiry_note_fa": ("چیپ‌های زیر تا هفته " + str(soon[0]["expires_gw"]) + " منقضی می‌شوند: "
                               + "، ".join(a["name_fa"] for a in soon)) if soon else None}


def league(cur_gw, by_id, my_ids):
    st = get(f"leagues-classic/{LEAGUE_ID}/standings/")
    rows = st["standings"]["results"]
    page = 2
    while st["standings"].get("has_next") and page <= 3:
        st2 = get(f"leagues-classic/{LEAGUE_ID}/standings/?page_standings={page}")
        rows += st2["standings"]["results"]
        st["standings"]["has_next"] = st2["standings"].get("has_next")
        page += 1

    def one(r):
        eid = r["entry"]
        h = get(f"entry/{eid}/history/")
        try:
            pk = get(f"entry/{eid}/event/{cur_gw}/picks/")
        except Exception:
            pk = {"picks": []}
        return r, h, pk

    data = pmap(one, rows)
    managers, owners, capd = [], {}, {}
    for r, h, pk in data:
        last = (h.get("current") or [{}])[-1]
        ids = [p["element"] for p in pk.get("picks", []) if p["element"] in by_id]
        cap = next((p["element"] for p in pk.get("picks", []) if p.get("is_captain")), None)
        team = [by_id[i] for i in ids]
        pred_next = None
        if len(team) == 15:
            lu = lineup(team, 0)
            pred_next = lu["exp_points"]
        is_me = r["entry"] == ENTRY_ID
        if not is_me:
            for i in ids:
                owners[i] = owners.get(i, 0) + 1
            if cap in by_id:
                capd[cap] = capd.get(cap, 0) + 1
        managers.append({"entry": r["entry"], "name": r["player_name"], "team_name": r["entry_name"],
                         "rank": r["rank"], "last_rank": r.get("last_rank"), "total": r["total"],
                         "gw_points": r["event_total"], "team_value": last.get("value", 0) / 10,
                         "bank": last.get("bank", 0) / 10, "transfers_total": sum(x.get("event_transfers", 0) for x in h.get("current", [])),
                         "chips_used": [{"name": c["name"], "gw": c["event"]} for c in h.get("chips", [])],
                         "active_chip": pk.get("active_chip"),
                         "captain": by_id[cap]["name"] if cap in by_id else None,
                         "pred_next": pred_next, "is_me": is_me})
    managers.sort(key=lambda m: m["rank"])
    n_riv = max(1, sum(1 for m in managers if not m["is_me"]))
    me = next((m for m in managers if m["is_me"]), None)
    mine_ids = my_ids
    diffs = sorted([{"name": by_id[i]["name"], "team": by_id[i]["team"], "rivals_owning": owners.get(i, 0),
                     "pred_next": by_id[i]["pred"][0], "total5": by_id[i]["total5"]}
                    for i in mine_ids if owners.get(i, 0) / n_riv <= 0.3], key=lambda d: -d["total5"])
    threats = sorted([{"name": by_id[i]["name"], "team": by_id[i]["team"], "pos": by_id[i]["pos"],
                       "price": by_id[i]["price"], "rivals_owning": c, "pred_next": by_id[i]["pred"][0],
                       "total5": by_id[i]["total5"]}
                      for i, c in owners.items() if i not in mine_ids and c / n_riv >= 0.5],
                     key=lambda d: -d["total5"])[:6]
    caps = {}
    for m in managers:
        if m["captain"] and not m["is_me"]:
            caps[m["captain"]] = caps.get(m["captain"], 0) + 1
    ranked = sorted([m for m in managers if m["pred_next"] is not None], key=lambda m: -m["pred_next"])
    return {"id": LEAGUE_ID, "name": st.get("league", {}).get("name"), "gw": cur_gw, "managers": managers,
            "my_rank": me["rank"] if me else None, "rivals": n_riv,
            "rival_captains": dict(sorted(caps.items(), key=lambda x: -x[1])),
            "pred_next_order": [m["name"] for m in ranked],
            "differentials": {"mine": diffs, "threats": threats},
            # rivals only (not me): id -> [owning, captaining]; aggregate counts, no per-rival detail
            "ownership": {str(i): [c, capd.get(i, 0)] for i, c in sorted(owners.items(), key=lambda x: -x[1])},
            "note_fa": "پیش‌بینی هفته بعد هر مدیر = بهترین ترکیب و کاپیتان از ۱۵ بازیکن آخرش (بدون انتقال جدید)"}


if __name__ == "__main__":
    main()
