"""Current-season (live FPL API) training data in the same shape as vaastav merged_gw.csv.

Used by scripts/retrain_fpl_model.py. Sources (public, no login):
  bootstrap-static/        players (position), teams, events (finished + data_checked)
  fixtures/                fixture id -> event, home/away teams, difficulties
  element-summary/{id}/    per-fixture history: total_points, minutes, xG, xA, xGI, xGC, bonus,
                           bps, ict_index, starts, defensive_contribution, value, selected, ...

element-summary responses are cached in <cache>/<season>/element_summary/{id}.json together with
the finished GW they were fetched for, so a rerun inside the same GW makes no requests.
Politeness: 4 parallel requests, retries with backoff.
"""
from __future__ import annotations
import json, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

API = "https://fantasy.premierleague.com/api/"
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}


def get(path, tries=4):
    for i in range(tries):
        try:
            req = Request(API + path, headers={"User-Agent": "Mozilla/5.0 shahabai-news"})
            with urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2.0 * (i + 1))


def last_finished_gw(bs) -> int:
    done = [e["id"] for e in bs["events"] if e.get("finished") and e.get("data_checked")]
    return max(done) if done else 0


def season_name(bs) -> str:
    """'2026-27' from the first GW deadline (season starts in Jul/Aug)."""
    y = int(bs["events"][0]["deadline_time"][:4])
    return f"{y}-{(y + 1) % 100:02d}"


def element_histories(bs, cache: Path, last_gw: int, workers=4):
    d = cache / "element_summary"
    d.mkdir(parents=True, exist_ok=True)
    ids = [e["id"] for e in bs["elements"]]
    stats = {"fetched": 0, "cached": 0, "failed": 0}

    def one(pid):
        p = d / f"{pid}.json"
        if p.exists():
            try:
                c = json.loads(p.read_text())
                if c.get("for_gw", 0) >= last_gw:
                    stats["cached"] += 1
                    return pid, c["history"]
            except Exception:
                pass
        try:
            h = get(f"element-summary/{pid}/")["history"]
        except Exception:
            stats["failed"] += 1
            return pid, None
        p.write_text(json.dumps({"for_gw": last_gw, "history": h}, separators=(",", ":")))
        stats["fetched"] += 1
        return pid, h

    with ThreadPoolExecutor(workers) as ex:
        res = dict(ex.map(one, ids))
    return res, stats


def build_frames(cache_root: Path, bs=None, fixtures=None):
    """Return (season, last_gw, teams_df, fixtures_df, gw_df, fetch_stats)."""
    import pandas as pd
    bs = bs or get("bootstrap-static/")
    fixtures = fixtures or get("fixtures/")
    season = season_name(bs)
    last_gw = last_finished_gw(bs)
    cache = cache_root / season
    hist, st = element_histories(bs, cache, last_gw)
    if st["failed"] > 0.05 * len(bs["elements"]):
        raise SystemExit(f"element-summary failed for {st['failed']} players")
    teams = pd.DataFrame([{"id": t["id"], "name": t["name"]} for t in bs["teams"]])
    tname = dict(zip(teams["id"], teams["name"]))
    fx = pd.DataFrame([{"id": f["id"], "event": f["event"] if f.get("event") else float("nan"),
                        "team_h": f["team_h"], "team_a": f["team_a"],
                        "team_h_difficulty": f["team_h_difficulty"], "team_a_difficulty": f["team_a_difficulty"]}
                       for f in fixtures])
    fxt = {f["id"]: (f["team_h"], f["team_a"]) for f in fixtures}
    pos = {e["id"]: POS[e["element_type"]] for e in bs["elements"]}
    rows = []
    for pid, h in hist.items():
        for r in h or []:
            g = r.get("round")
            if not g or g > last_gw or r["fixture"] not in fxt:
                continue
            th, ta = fxt[r["fixture"]]
            rows.append({**r, "element": pid, "GW": g, "position": pos[pid],
                         "team": tname[th if r["was_home"] else ta], "xP": float("nan")})
    gw = pd.DataFrame(rows)
    return season, last_gw, teams, fx, gw, st
