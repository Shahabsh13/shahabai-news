#!/usr/bin/env python3
"""Shahab's Fantasy Premier League team -> data/fpl.json.
Public FPL API (no login): bootstrap-static, fixtures, entry, picks, transfers.
Adds simple suggestions: captain, players to watch/sell, replacements in budget."""
from __future__ import annotations
import json, re, urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ENTRY_ID = 10441329
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "fpl.json"
API = "https://fantasy.premierleague.com/api/"
POS = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}
POS_FA = {1: "دروازه‌بان", 2: "مدافع", 3: "هافبک", 4: "مهاجم"}

def get(path):
    req = Request(API + path, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_news import translate_fa as _tr

def tr_fa(text):
    try:
        return _tr(text)
    except Exception:
        return ""

def f(x):
    try:
        return float(x)
    except Exception:
        return 0.0

def main():
    bs = get("bootstrap-static/")
    fixtures = get("fixtures/?future=1")
    entry = get(f"entry/{ENTRY_ID}/")
    teams = {t["id"]: t for t in bs["teams"]}
    els = {e["id"]: e for e in bs["elements"]}
    events = bs["events"]
    cur = next((e for e in events if e["is_current"]), None)
    nxt = next((e for e in events if e["is_next"]), None)
    cur_id = entry.get("current_event") or (cur and cur["id"])

    picks_data = get(f"entry/{ENTRY_ID}/event/{cur_id}/picks/")
    picks = [dict(p) for p in picks_data["picks"]]
    hist = picks_data.get("entry_history", {})
    bank = hist.get("bank", entry.get("last_deadline_bank", 0))

    # Apply transfers already made for the next gameweek (not in picks yet).
    pending = []
    if nxt:
        try:
            for t in get(f"entry/{ENTRY_ID}/transfers/"):
                if t.get("event") == nxt["id"]:
                    pending.append(t)
                    for p in picks:
                        if p["element"] == t["element_out"]:
                            p["element"] = t["element_in"]
                    bank += t.get("element_out_cost", 0) - t.get("element_in_cost", 0)
        except Exception:
            pass

    # Next 3 fixtures per team.
    upcoming = {tid: [] for tid in teams}
    for fx in sorted(fixtures, key=lambda x: (x.get("event") or 99, x.get("kickoff_time") or "")):
        if not fx.get("event"):
            continue
        for side, opp, home, diff in (("team_h", "team_a", True, "team_h_difficulty"),
                                      ("team_a", "team_h", False, "team_a_difficulty")):
            lst = upcoming[fx[side]]
            if len(lst) < 5:
                lst.append({"gw": fx["event"], "opp": teams[fx[opp]]["short_name"],
                            "home": home, "fdr": fx[diff]})

    def recent(eid):
        """Last 5 played gameweeks for a squad player (element-summary)."""
        try:
            h = get(f"element-summary/{eid}/").get("history", [])[-5:]
        except Exception:
            return []
        return [{"gw": x["round"], "opp": teams[x["opponent_team"]]["short_name"], "home": x["was_home"],
                 "points": x["total_points"], "minutes": x["minutes"], "goals": x["goals_scored"],
                 "assists": x["assists"], "cs": x["clean_sheets"], "bonus": x["bonus"]} for x in h]

    _rc = {}
    def recent_cached(eid):
        if eid not in _rc:
            _rc[eid] = recent(eid)
        return _rc[eid]

    def shirt(e):
        code = teams[e["team"]]["code"]
        gk = "_1" if e["element_type"] == 1 else ""
        return f"https://fantasy.premierleague.com/dist/img/shirts/standard/shirt_{code}{gk}-66.webp"

    def player(eid, pick=None):
        e = els[eid]
        news = e.get("news") or ""
        fx = upcoming.get(e["team"], [])
        return {
            "id": eid, "name": e["web_name"], "team": teams[e["team"]]["short_name"],
            "shirt": shirt(e),
            "pos": POS[e["element_type"]], "pos_fa": POS_FA[e["element_type"]],
            "price": e["now_cost"] / 10, "form": f(e["form"]), "ep_next": f(e["ep_next"]),
            "total_points": e["total_points"], "gw_points": e.get("event_points", 0),
            "selected_by": f(e["selected_by_percent"]),
            "status": e["status"], "chance": e.get("chance_of_playing_next_round"),
            "news": news, "news_fa": tr_fa(news) if news else "",
            "fixtures": fx, "recent": recent(eid), "fdr3": round(sum(x["fdr"] for x in fx[:3]) / len(fx[:3]), 1) if fx else None,
            "starter": (pick or {}).get("position", 99) <= 11,
            "captain": bool((pick or {}).get("is_captain")),
            "vice": bool((pick or {}).get("is_vice_captain")),
            "slot": (pick or {}).get("position"),
        }

    squad = [player(p["element"], p) for p in sorted(picks, key=lambda x: x["position"])]
    owned = {p["id"] for p in squad}
    team_count = {}
    for p in squad:
        team_count[p["team"]] = team_count.get(p["team"], 0) + 1

    def available(p):
        return p["status"] == "a" or (p["chance"] is not None and p["chance"] >= 75)

    # Captain: best expected points among available starters.
    cands = sorted([p for p in squad if p["starter"] and available(p)], key=lambda p: -p["ep_next"])
    captain = None
    if cands:
        c = cands[0]
        fx0 = c["fixtures"][0] if c["fixtures"] else None
        why = f"بیشترین امتیاز پیش‌بینی‌شده ({c['ep_next']}) و فرم {c['form']}"
        if fx0:
            why += f"؛ بازی بعد با {fx0['opp']} {'در خانه' if fx0['home'] else 'بیرون'}"
        captain = {"name": c["name"], "team": c["team"], "reason": why,
                   "alt": cands[1]["name"] if len(cands) > 1 else None}

    # Players to sell: unavailable/doubtful, or weak expected points with hard fixtures.
    sell = []
    for p in squad:
        reason = ""
        if p["status"] in ("i", "s", "u", "n"):
            reason = "مصدوم یا محروم" if p["status"] in ("i", "s") else "در دسترس نیست"
        elif p["chance"] is not None and p["chance"] < 75:
            reason = f"احتمال بازی {p['chance']}٪"
        elif p["starter"] and p["ep_next"] < 2.5 and (p["fdr3"] or 0) >= 3.5:
            reason = "پیش‌بینی امتیاز پایین و بازی‌های سخت"
        if reason:
            sell.append({"id": p["id"], "name": p["name"], "team": p["team"], "pos": p["pos"],
                         "price": p["price"], "reason": reason, "news_fa": p["news_fa"]})

    # Replacements within budget for each sell candidate (max 3 per club).
    def replacements(out):
        budget = out["price"] + bank / 10
        pos_type = {v: k for k, v in POS.items()}[out["pos"]]
        pool = []
        for e in els.values():
            if e["element_type"] != pos_type or e["id"] in owned or e["status"] != "a":
                continue
            if e["now_cost"] / 10 > budget + 1e-9:
                continue
            short = teams[e["team"]]["short_name"]
            if team_count.get(short, 0) - (1 if short == out["team"] else 0) >= 3:
                continue
            pool.append(e)
        pool.sort(key=lambda e: -(f(e["ep_next"]) + f(e["form"]) * 0.3))
        res = []
        for e in pool[:3]:
            p = player(e["id"])
            res.append({k: p[k] for k in ("name", "team", "price", "form", "ep_next", "fixtures", "selected_by")})
        return res

    for s in sell:
        s["replacements"] = replacements(s)

    # FPL news items from the site's own feed that mention squad players.
    mentions = []
    try:
        news = json.loads((ROOT / "data" / "news.json").read_text(encoding="utf-8")).get("items", [])
        names = [p["name"] for p in squad if len(p["name"]) > 3]
        for it in news:
            text = it.get("title", "") + " " + it.get("summary", "")
            hit = [n for n in names if re.search(r"\b" + re.escape(n) + r"\b", text)]
            if hit:
                mentions.append({"id": it.get("id"), "title": it.get("title_fa") or it.get("title"),
                                 "url": it.get("url"), "players": hit, "published_at": it.get("published_at")})
        mentions = sorted(mentions, key=lambda x: x.get("published_at") or "", reverse=True)[:8]
    except Exception:
        pass

    # Gameweek overview for everyone (not only Shahab's squad).
    def brief(e, extra=None):
        d = {"name": e["web_name"], "team": teams[e["team"]]["short_name"], "shirt": shirt(e), "pos": POS[e["element_type"]],
             "pos_fa": POS_FA[e["element_type"]], "price": e["now_cost"] / 10,
             "selected_by": f(e["selected_by_percent"]), "mine": e["id"] in owned,
             "id": e["id"], "pos_fa": POS_FA[e["element_type"]], "form": f(e["form"]), "ep_next": f(e["ep_next"]),
             "total_points": e["total_points"], "status": e["status"],
             "chance": e.get("chance_of_playing_next_round"), "fixtures": upcoming.get(e["team"], [])[:3],
             "recent": recent_cached(e["id"])}
        d.update(extra or {})
        return d
    all_el = list(els.values())
    injuries = [e for e in all_el if e["status"] in ("i", "d", "s") and f(e["selected_by_percent"]) >= 1.0]
    injuries.sort(key=lambda e: (-1 if e["id"] in owned else 0, -f(e["selected_by_percent"])))
    injuries = [brief(e, {"status": e["status"], "chance": e.get("chance_of_playing_next_round"),
                          "news": e.get("news") or "", "news_fa": tr_fa(e.get("news") or "")})
                for e in injuries[:15]]
    top_by_pos = {}
    for t, label in POS.items():
        best = sorted([e for e in all_el if e["element_type"] == t], key=lambda e: -e.get("event_points", 0))[:3]
        top_by_pos[label] = [brief(e, {"points": e.get("event_points", 0)}) for e in best]
    risers = sorted([e for e in all_el if e.get("cost_change_event", 0) > 0],
                    key=lambda e: (-e["cost_change_event"], -f(e["selected_by_percent"])))[:8]
    fallers = sorted([e for e in all_el if e.get("cost_change_event", 0) < 0],
                     key=lambda e: (e["cost_change_event"], -f(e["selected_by_percent"])))[:8]
    t_in = sorted(all_el, key=lambda e: -e.get("transfers_in_event", 0))[:5]
    t_out = sorted(all_el, key=lambda e: -e.get("transfers_out_event", 0))[:5]
    ev = next((e for e in events if e["id"] == cur_id), {})
    overview = {
        "gw": cur_id, "finished": ev.get("finished"), "data_checked": ev.get("data_checked"),
        "average": ev.get("average_entry_score"), "highest": ev.get("highest_score"),
        "injuries": injuries, "top_by_pos": top_by_pos,
        "risers": [brief(e, {"change": e["cost_change_event"] / 10}) for e in risers],
        "fallers": [brief(e, {"change": e["cost_change_event"] / 10}) for e in fallers],
        "transfers_in": [brief(e, {"count": e.get("transfers_in_event", 0)}) for e in t_in],
        "transfers_out": [brief(e, {"count": e.get("transfers_out_event", 0)}) for e in t_out],
    }

    out = {
        "overview": overview,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "entry_id": ENTRY_ID,
        "team_name": entry.get("name"),
        "overall_rank": entry.get("summary_overall_rank"),
        "total_points": entry.get("summary_overall_points"),
        "gw": cur_id, "gw_points": entry.get("summary_event_points"),
        "gw_rank": entry.get("summary_event_rank"),
        "bank": bank / 10, "team_value": hist.get("value", 0) / 10,
        "next_gw": nxt["id"] if nxt else None,
        "deadline": nxt["deadline_time"] if nxt else None,
        "pending_transfers": len(pending),
        "captain_pick": captain, "sell": sell, "squad": squad, "player_news": mentions,
        "link": f"https://fantasy.premierleague.com/entry/{ENTRY_ID}/event/{cur_id}",
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"FPL: {len(squad)} players, {len(sell)} sell flags, deadline {out['deadline']}")

if __name__ == "__main__":
    main()
