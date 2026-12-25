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
                    bank += t.get("element_out_cost", 0) - t.get("element_in_cost", 0)
        except Exception:
            pass
    # incoming player takes the sold player's slot; chains (A->B then B->C) resolve in any list order
    left, moved = list(pending), True
    while left and moved:
        moved, rest = False, []
        for t in left:
            p = next((x for x in picks if x["element"] == t["element_out"]), None)
            if p is None or any(x["element"] == t["element_in"] for x in picks):
                rest.append(t); continue
            p["element"] = t["element_in"]; moved = True
        left = rest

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
             "chance": e.get("chance_of_playing_next_round"), "fixtures": upcoming.get(e["team"], []),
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
    try:
        out["analysis"] = build_analysis(bs, events, teams, els, entry, cur_id, nxt, picks_data,
                                         squad, bank, upcoming, pending)
    except Exception as ex:
        out["analysis"] = {"error": f"analysis failed: {ex}"}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"FPL: {len(squad)} players, {len(sell)} sell flags, deadline {out['deadline']}")


# ---------------------------------------------------------------- analysis
def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default

def best_xi(players):
    """players: [{pos, points, ...}] (15). Best legal XI: 1 GK, 3-5 DEF, 2-5 MID, 1-3 FWD."""
    by = {k: sorted([p for p in players if p["pos"] == k], key=lambda p: -p["points"]) for k in POS.values()}
    best = None
    for d in range(3, 6):
        for m in range(2, 6):
            fw = 10 - d - m
            if fw < 1 or fw > 3:
                continue
            if len(by["GK"]) < 1 or len(by["DEF"]) < d or len(by["MID"]) < m or len(by["FWD"]) < fw:
                continue
            xi = by["GK"][:1] + by["DEF"][:d] + by["MID"][:m] + by["FWD"][:fw]
            tot = sum(p["points"] for p in xi)
            if best is None or tot > best[0]:
                best = (tot, xi, f"{d}-{m}-{fw}")
    return best

def free_transfers(history, started_event, upto_gw, max_ft=5):
    """FT available for gameweek upto_gw (1/GW, rolled, max 5; WC/FH keep the bank)."""
    chips = {c["event"]: c["name"] for c in history.get("chips", [])}
    rows = {r["event"]: r for r in history.get("current", [])}
    ft = None
    for gw in range(started_event, upto_gw):
        if ft is None:          # squad-building GW: unlimited, then 1 FT next GW
            ft = 1
            continue
        used = rows.get(gw, {}).get("event_transfers", 0)
        if chips.get(gw) not in ("wildcard", "freehit"):
            ft = max(ft - used, 0)
        ft = min(max_ft, ft + 1)
    return ft if ft is not None else 1

def build_analysis(bs, events, teams, els, entry, cur_id, nxt, picks_data, squad, bank, upcoming, pending):
    eid = ENTRY_ID
    ev = next((e for e in events if e["id"] == cur_id), {})
    eh = picks_data.get("entry_history", {})
    history = _safe(lambda: get(f"entry/{eid}/history/"), {}) or {}
    live = _safe(lambda: {x["id"]: x["stats"] for x in get(f"event/{cur_id}/live/")["elements"]}, {}) or {}
    chip = picks_data.get("active_chip")
    cap_mult = 3 if chip == "3xc" else 2
    def pts(i): return (live.get(i) or {}).get("total_points", els[i].get("event_points", 0) if i in els else 0)
    def mins(i): return (live.get(i) or {}).get("minutes", 0)
    def nm(i): return els[i]["web_name"] if i in els else str(i)
    def tname(i): return teams[els[i]["team"]]["short_name"] if i in els else ""
    A = {"gw": cur_id, "finished": ev.get("finished"), "chip": chip,
         "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}

    # --- headline
    def head():
        rows = history.get("current", [])
        cur = next((r for r in rows if r["event"] == cur_id), eh)
        prev = next((r for r in rows if r["event"] == cur_id - 1), None)
        A["points"] = cur.get("points")
        A["hit"] = cur.get("event_transfers_cost", 0)
        A["average"] = ev.get("average_entry_score")
        A["highest"] = ev.get("highest_score")
        A["gw_rank"] = cur.get("rank")
        A["rank"] = cur.get("overall_rank")
        A["rank_change"] = (prev["overall_rank"] - cur["overall_rank"]) if prev and cur.get("overall_rank") else None
        A["percentile"] = cur.get("percentile_rank")
        A["history"] = [{"gw": r["event"], "rank": r.get("overall_rank"), "points": r.get("points")} for r in rows]
        diff = (A["points"] or 0) - (A["average"] or 0)
        if diff > 0:
            v = f"بالاتر از میانگین با {diff} امتیاز"
        elif diff < 0:
            v = f"پایین‌تر از میانگین با {-diff} امتیاز"
        else:
            v = "دقیقاً هم‌اندازه میانگین"
        rc = A["rank_change"]
        if rc:
            v += f"؛ رتبه کلی {abs(rc):,} پله {'بالا رفت' if rc > 0 else 'پایین آمد'}"
        if cur.get("percentile_rank"):
            v += f" (جزو {cur['percentile_rank']}٪ برتر این هفته)"
        A["verdict"] = v
    _safe(head)

    picks = picks_data.get("picks", [])
    mine = [{"id": p["element"], "name": nm(p["element"]), "team": tname(p["element"]),
             "pos": POS[els[p["element"]]["element_type"]], "points": pts(p["element"]),
             "minutes": mins(p["element"]), "mult": p.get("multiplier", 0),
             "slot": p["position"], "captain": p.get("is_captain"), "vice": p.get("is_vice_captain")}
            for p in picks if p["element"] in els]
    xi = [p for p in mine if p["mult"] > 0]       # final XI after autosubs
    bench = [p for p in mine if p["mult"] == 0]

    # --- captain
    def cap():
        c = next((p for p in mine if p["captain"]), None)
        counted = c["points"] * c["mult"] if c else 0
        b = max(xi, key=lambda p: p["points"]) if xi else None
        bp = b["points"] * cap_mult if b else 0
        bonus = sum(p["points"] * (p["mult"] - 1) for p in mine if p["mult"] > 1)  # extra pts the armband gave
        A["captain"] = {"name": c["name"] if c else None, "raw_points": c["points"] if c else None,
                        "points": counted, "played": bool(c and c["minutes"] > 0),
                        "best_possible_captain": {"name": b["name"], "points": bp} if b else None,
                        # team points lost by not captaining the best starter
                        "lost_vs_best": max((b["points"] if b else 0) * (cap_mult - 1) - bonus, 0)}
    _safe(cap)

    # --- bench
    def bch():
        bb = max(bench, key=lambda p: p["points"]) if bench else None
        subs = [{"in": nm(s["element_in"]), "out": nm(s["element_out"]),
                 "in_points": pts(s["element_in"])} for s in picks_data.get("automatic_subs", [])]
        A["bench"] = {"points_on_bench": eh.get("points_on_bench"),
                      "best_bench_player": {"name": bb["name"], "points": bb["points"]} if bb else None,
                      "players": [{"name": p["name"], "points": p["points"], "minutes": p["minutes"]}
                                  for p in sorted(bench, key=lambda p: p["slot"])],
                      "autosubs": subs}
    _safe(bch)

    # --- optimal XI (hindsight)
    def opt():
        r = best_xi(mine)
        if not r:
            return
        tot, oxi, form = r
        capp = max(oxi, key=lambda p: p["points"])
        optimal = tot + capp["points"] * (cap_mult - 1)
        actual = sum(p["points"] * p["mult"] for p in mine)
        A["optimal"] = {"points": optimal, "formation": form, "captain": capp["name"],
                        "players": [p["name"] for p in oxi], "actual": actual,
                        "diff": optimal - actual,
                        "note": "امتیاز بدون کسر هزینه انتقال" if A.get("hit") else ""}
    _safe(opt)

    # --- transfers this GW
    all_tr = _safe(lambda: get(f"entry/{eid}/transfers/"), []) or []
    def trs():
        lst = []
        for t in [t for t in all_tr if t.get("event") == cur_id]:
            ip, op = pts(t["element_in"]), pts(t["element_out"])
            lst.append({"in": nm(t["element_in"]), "out": nm(t["element_out"]),
                        "in_points": ip, "out_points": op, "net": ip - op,
                        "in_cost": t.get("element_in_cost", 0) / 10, "out_cost": t.get("element_out_cost", 0) / 10})
        cost = eh.get("event_transfers_cost", 0)
        net = sum(x["net"] for x in lst) - cost
        if not lst:
            v = "این هفته انتقالی انجام نشد"
        elif net > 0:
            v = f"انتقال‌ها جواب داد: {net}+ امتیاز"
        elif net < 0:
            v = f"انتقال‌ها ضرر داد: {net} امتیاز"
        else:
            v = "انتقال‌ها سود و ضرری نداشت"
        if chip in ("wildcard", "freehit"):
            v += f" (چیپ {chip} فعال بود)"
        A["transfers"] = {"count": eh.get("event_transfers", len(lst)), "cost": cost, "list": lst,
                          "net_total": net, "verdict": v}
    _safe(trs)

    # --- positions & performers
    def posi():
        A["positions"] = {k: sum(p["points"] for p in xi if p["pos"] == k) for k in POS.values()}
        f3 = lambda p: {"name": p["name"], "team": p["team"], "pos": p["pos"], "points": p["points"], "minutes": p["minutes"]}
        A["top_performers"] = [f3(p) for p in sorted(xi, key=lambda p: -p["points"])[:3]]
        A["flops"] = [f3(p) for p in sorted(xi, key=lambda p: (p["points"], p["minutes"]))[:3]]
    _safe(posi)

    # ---------------- suggestions for next GW
    S = {}
    A["suggestions"] = S
    ngw = nxt["id"] if nxt else None
    S["gw"] = ngw
    def fx_next(p):
        return [x for x in p["fixtures"] if x["gw"] == ngw]
    def fdr_next(p):
        fx = fx_next(p)
        return (sum(x["fdr"] for x in fx) / len(fx)) if fx else None
    def ok(p):
        return p["status"] == "a" or (p["chance"] or 0) >= 75

    def capsug():
        res = []
        for p in squad:
            fn = fdr_next(p)
            if fn is None:
                continue
            score = p["ep_next"] * 1.0 + p["form"] * 0.3 - (fn - 3) * 0.8
            if not ok(p):
                score -= 3
            fx = fx_next(p)
            opp = "، ".join(f"{x['opp']} ({'خانه' if x['home'] else 'بیرون'})" for x in fx)
            why = f"پیش‌بینی {p['ep_next']}، فرم {p['form']}، بازی با {opp}"
            if len(fx) > 1:
                why += "؛ دو بازی در این هفته"
            if not p["starter"]:
                why += "؛ الان روی نیمکت است"
            if not ok(p):
                why += "؛ احتمال غیبت"
            res.append({"name": p["name"], "team": p["team"], "score": round(score, 2), "reason": why})
        S["captain"] = sorted(res, key=lambda x: -x["score"])[:3]
    _safe(capsug)

    ft = _safe(lambda: free_transfers(history, entry.get("started_event") or 1, ngw,
                                      1 + bs["game_settings"].get("max_extra_free_transfers", 4)))
    ft_left = max(ft - len(pending), 0) if ft is not None else None
    S["free_transfers"] = {"available": ft, "already_made": len(pending), "left": ft_left,
                           "note": "محاسبه از روی تاریخچه (۱ انتقال در هفته، حداکثر ۵ ذخیره)؛ انتقال رایگان هدیه (مثل AFCON) حساب نشده"}

    # selling price: purchase price from transfers, else price in the start GW; sell-on fee 50%
    def sell_price(p):
        now = round(p["price"] * 10)
        buy = None
        for t in all_tr:                        # newest first
            if t["element_in"] == p["id"]:
                buy = t["element_in_cost"]
                break
        if buy is None:
            h = _safe(lambda: get(f"element-summary/{p['id']}/")["history"], []) or []
            r = next((x for x in h if x["round"] >= (entry.get("started_event") or 1)), None)
            buy = r["value"] if r else None
        if buy is None:
            return now, False
        return (buy + (now - buy) // 2 if now > buy else now), True

    def trsug():
        cnt = {}
        for p in squad:
            cnt[p["team"]] = cnt.get(p["team"], 0) + 1
        owned = {p["id"] for p in squad}
        played_gws = max(cur_id or 1, 1)
        def rel(e):
            return min(e.get("minutes", 0) / (90 * played_gws), 1.0)
        def fdr3(team_id):
            fx = upcoming.get(team_id, [])[:3]
            return sum(x["fdr"] for x in fx) / len(fx) if fx else 3
        def score_e(e):
            return f(e["ep_next"]) + f(e["form"]) * 0.5 + (3 - fdr3(e["team"])) * 0.7 + rel(e)
        lowest = {}
        for p in squad:
            if p["pos"] not in lowest or p["ep_next"] < lowest[p["pos"]]["ep_next"]:
                lowest[p["pos"]] = p
        weak = []
        for p in squad:
            why = []
            if p["status"] != "a":
                why.append({"i": "مصدوم", "s": "محروم", "d": "مشکوک", "u": "در دسترس نیست",
                            "n": "غایب"}.get(p["status"], "مشکل بازی"))
            elif p["chance"] is not None and p["chance"] < 75:
                why.append(f"احتمال بازی {p['chance']}٪")
            if lowest.get(p["pos"]) is p:
                why.append("کمترین پیش‌بینی در پستش")
            if (p["fdr3"] or 0) >= 4:
                why.append("سه بازی سخت پیش رو")
            if why:
                weak.append((p, why))
        out = []
        for p, why in weak:
            sp, known = sell_price(p)
            budget = sp + round(bank)
            ptype = {v: k for k, v in POS.items()}[p["pos"]]
            pool = []
            for e in els.values():
                if e["element_type"] != ptype or e["id"] in owned or e["status"] != "a":
                    continue
                if e["now_cost"] > budget:
                    continue
                short = teams[e["team"]]["short_name"]
                if cnt.get(short, 0) - (1 if short == p["team"] else 0) >= 3:
                    continue
                pool.append(e)
            if not pool:
                continue
            best = max(pool, key=score_e)
            gain = round(score_e(best) - score_e(els[p["id"]]), 2)
            if gain <= 0:
                continue
            fx = upcoming.get(best["team"], [])[:3]
            out.append({"out": p["name"], "out_team": p["team"], "sell_price": sp / 10,
                        "sell_price_known": known,
                        "in": best["web_name"], "in_team": teams[best["team"]]["short_name"],
                        "price": best["now_cost"] / 10, "ep_next": f(best["ep_next"]), "form": f(best["form"]),
                        "next3": [f"{x['opp']}{'(H)' if x['home'] else '(A)'}" for x in fx],
                        "reason": "، ".join(why) + f" ← {best['web_name']} با فرم {best['form']} و پیش‌بینی {best['ep_next']}",
                        "gain": gain})
        out.sort(key=lambda x: -x["gain"])
        out = out[:3]
        for i, s in enumerate(out):
            s["hit"] = 0 if (ft_left is None or i < ft_left) else -4
            s["worth_hit"] = s["hit"] == 0 or s["gain"] > 4
        S["transfers"] = out
        if ft_left is None:
            S["transfers_note"] = "تعداد انتقال رایگان دقیق معلوم نیست"
        elif len(out) > ft_left:
            S["transfers_note"] = f"{ft_left} انتقال رایگان داری؛ بیشتر از آن هر انتقال ۴- امتیاز"
        else:
            S["transfers_note"] = f"{ft_left} انتقال رایگان داری"
    _safe(trsug)

    def bord():
        bn = [p for p in squad if not p["starter"]]
        gk = [p for p in bn if p["pos"] == "GK"]
        outf = sorted([p for p in bn if p["pos"] != "GK"],
                      key=lambda p: -(p["ep_next"] if fdr_next(p) is not None and ok(p) else -1))
        order = [p["name"] for p in outf]
        txt = "ترتیب پیشنهادی نیمکت: " + "، ".join(order)
        if gk:
            txt += f" (دروازه‌بان ذخیره: {gk[0]['name']})"
        starters = [p for p in squad if p["starter"] and p["pos"] != "GK"]
        if outf and starters:
            top = outf[0]
            same = [p for p in starters if p["pos"] == top["pos"]]
            w = min(same or starters, key=lambda p: p["ep_next"])
            if top["ep_next"] > w["ep_next"] + 1 and w["pos"] == top["pos"]:
                txt += f"؛ بهتر است {top['name']} به جای {w['name']} بازی کند"
        S["bench_order"] = txt
        S["bench_order_list"] = order
    _safe(bord)

    def notes():
        n = []
        doubt = [p["name"] for p in squad if p["status"] != "a" or (p["chance"] is not None and p["chance"] < 75)]
        if doubt:
            n.append("وضعیت مشکوک: " + "، ".join(doubt[:4]) + " — قبل از ددلاین چک کن")
        blank = [p["name"] for p in squad if ngw and fdr_next(p) is None]
        dbl = [p["name"] for p in squad if len(fx_next(p)) > 1]
        if blank:
            n.append("بدون بازی در هفته بعد: " + "، ".join(blank[:5]))
        if dbl:
            n.append("دو بازی در هفته بعد: " + "، ".join(dbl[:5]))
        used = [(c["name"], c["event"]) for c in history.get("chips", [])]
        avail, stops = [], []
        for c in bs.get("chips", []):
            if ngw and c["start_event"] <= ngw <= c["stop_event"]:
                if not any(u == c["name"] and c["start_event"] <= g <= c["stop_event"] for u, g in used):
                    avail.append(c["name"])
                    stops.append(c["stop_event"])
        if avail and len(n) < 3:
            fa = {"wildcard": "وایلدکارت", "freehit": "فری‌هیت", "bboost": "بنچ بوست", "3xc": "کاپیتان سه‌برابر"}
            n.append("چیپ‌های استفاده‌نشده: " + "، ".join(fa.get(a, a) for a in avail)
                     + f" — تا هفته {min(stops)} وقت داری")
        S["notes"] = n[:3]
        S["chips_available"] = avail
    _safe(notes)
    return A

if __name__ == "__main__":
    main()
