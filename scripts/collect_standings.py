"""League tables -> data/standings.json (Iran via football360, others via ESPN)."""
import json, time, urllib.request
from datetime import datetime, timezone

IRAN_TREND = "93187c91-9b17-492b-954c-cef238ca6a32"
ESPN = [("eng.1", "Premier League"), ("esp.1", "LaLiga"), ("ita.1", "Serie A"), ("ger.1", "Bundesliga"),
        ("fra.1", "Ligue 1"), ("ksa.1", "Saudi Pro League"), ("por.1", "Primeira Liga"),
        ("ned.1", "Eredivisie"), ("tur.1", "Süper Lig")]


def get(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as e:
            err = e; time.sleep(2 + i * 3)
    raise err


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def iran():
    d = get(f"https://football360.ir/api/base/v2/competition-trends/{IRAN_TREND}/standings/")
    rows = []
    for r in d["competition_trend_stages"][0]["standing_table"]:
        p, w, l = r["played_matches"], r["won_matches"], r["lost_matches"]
        rows.append({"rank": r["rank"], "team": r["team"]["title"], "logo": r["team"].get("logo"),
                     "p": p, "w": w, "d": p - w - l, "l": l, "gf": r["scored_goals"], "ga": r["conceded_goals"],
                     "gd": r["goal_difference"], "pts": r["score"],
                     "form": [f.get("state") for f in (r.get("form") or [])][-5:], "zone": None})
    upd = d.get("standing_last_update")
    return {"code": "irn", "name": "لیگ برتر ایران", "lang": "fa", "rows": rows,
            "week": max((r["p"] for r in rows), default=0), "updated_at": iso(upd) if upd else None}


def espn(code, name):
    d = get(f"https://site.api.espn.com/apis/v2/sports/soccer/{code}/standings")
    entries = d["children"][0]["standings"]["entries"]
    rows = []
    for e in entries:
        s = {(x.get("abbreviation") or x["name"]): x.get("value") for x in e["stats"]}
        t = e["team"]
        note = e.get("note") or {}
        rows.append({"rank": int(s.get("R") or 0), "team": t.get("shortDisplayName") or t["displayName"],
                     "logo": (t.get("logos") or [{}])[0].get("href"),
                     "p": int(s.get("GP") or 0), "w": int(s.get("W") or 0), "d": int(s.get("D") or 0), "l": int(s.get("L") or 0),
                     "gf": int(s.get("F") or 0), "ga": int(s.get("A") or 0), "gd": int(s.get("GD") or 0), "pts": int(s.get("P") or 0),
                     "form": [], "zone": {"color": note.get("color"), "label": note.get("description")} if note else None})
    rows.sort(key=lambda r: r["rank"] or 99)
    return {"code": code, "name": name, "lang": "en", "rows": rows,
            "week": max((r["p"] for r in rows), default=0), "updated_at": None}


def main():
    now = datetime.now(timezone.utc).isoformat()
    out, errors = [], []
    for fn, args in [(iran, ())] + [(espn, a) for a in ESPN]:
        try:
            lg = fn(*args)
            lg["updated_at"] = lg["updated_at"] or now
            out.append(lg)
        except Exception as e:
            errors.append(f"{args[0] if args else 'irn'}: {e}")
    if not out:
        raise SystemExit("no standings")
    json.dump({"generated_at": now, "leagues": out, "errors": errors},
              open("data/standings.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(len(out), "tables", errors)


if __name__ == "__main__":
    main()
