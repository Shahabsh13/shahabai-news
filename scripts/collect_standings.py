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


def espn(code, name, entries=None):
    if entries is None:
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


# continental league phases: ESPN slug, Persian title, zones by rank (from, to, colour, Persian label)
UEFA_Z = [(1, 8, "#81D6AC", "صعود مستقیم به یک‌هشتم"), (9, 24, "#B5E7CE", "پلی‌آف حذفی"), (25, 36, "#FF7F84", "حذف")]
ACL_Z = [(1, 8, "#81D6AC", "صعود به یک‌هشتم"), (9, 16, "#FF7F84", "حذف")]
CUPS = [("uefa.champions", "لیگ قهرمانان اروپا", UEFA_Z), ("uefa.europa", "لیگ اروپا", UEFA_Z),
        ("uefa.europa.conf", "لیگ کنفرانس اروپا", UEFA_Z)]
ACL_REG = {"west": "غرب", "east": "شرق"}


def zoned(lg, zones):
    for r in lg["rows"]:
        z = next((z for z in zones if z[0] <= r["rank"] <= z[1]), None)
        r["zone"] = {"color": z[2], "label": z[3]} if z else None
    return lg


def cup(code, name, zones):
    return [zoned(espn(code, name), zones)]


def acl():
    d = get("https://site.api.espn.com/apis/v2/sports/soccer/afc.champions/standings")
    out = {}
    for c in d.get("children") or []:
        reg = next((k for k in ACL_REG if k in (c.get("name") or "").lower()), None)
        if reg and c["standings"]["entries"]:
            out[reg] = zoned(espn("afc.champions." + reg, "لیگ نخبگان آسیا · " + ACL_REG[reg], c["standings"]["entries"]), ACL_Z)
    if not out:
        raise ValueError("no ACL regions")
    return [out[k] for k in ("west", "east") if k in out]


def main():
    now = datetime.now(timezone.utc).isoformat()
    out, errors = [], []
    jobs = [(iran, ())] + [(espn, a) for a in ESPN] + [(cup, a) for a in CUPS] + [(acl, ())]
    for fn, args in jobs:
        try:
            res = fn(*args)
            for lg in res if isinstance(res, list) else [res]:
                lg["updated_at"] = lg["updated_at"] or now
                out.append(lg)
        except Exception as e:
            errors.append(f"{args[0] if args else fn.__name__}: {e}")
    if not out:
        raise SystemExit("no standings")
    json.dump({"generated_at": now, "leagues": out, "errors": errors},
              open("data/standings.json", "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(len(out), "tables", errors)


if __name__ == "__main__":
    main()
