#!/usr/bin/env python3
"""Collect football results for the last days.

Iran Pro League: football360.ir (Persian names, events, goal clips).
Foreign leagues: ESPN public API (English names and details).
Writes data/scores.json. Finished matches already in the file keep their
details, so each run only fetches what changed.
"""
import gzip, json, re, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "scores.json"
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/124 Mobile Safari/537.36"
DAYS_BACK, DAYS_AHEAD = 5, 2

IRAN = {"id": "irn", "name": "لیگ برتر ایران", "trend": "93187c91-9b17-492b-954c-cef238ca6a32",
        "logo": "https://static.football360.ir/nesta2/media/uploads/competitions/2022/12/20/%D9%84%DB%8C%DA%AF_%D8%A8%D8%B1_E1ywpuF.png?width=72&q=75"}
# Foreign leagues in order of popularity.
ESPN = [
    # Big national-team tournaments first (they only show up while they are being played).
    ("fifa.world", "FIFA World Cup"), ("uefa.euro", "UEFA European Championship"), ("conmebol.america", "Copa América"),
    # Club football by popularity.
    ("eng.1", "Premier League"), ("esp.1", "LaLiga"), ("uefa.champions", "UEFA Champions League"),
    ("ita.1", "Serie A"), ("ger.1", "Bundesliga"), ("fra.1", "Ligue 1"),
    # Other national-team competitions.
    ("afc.asian.cup", "AFC Asian Cup"), ("uefa.nations", "UEFA Nations League"), ("fifa.worldq.afc", "FIFA World Cup Qualifying - AFC"),
    ("fifa.worldq.uefa", "FIFA World Cup Qualifying - UEFA"), ("fifa.worldq.conmebol", "FIFA World Cup Qualifying - CONMEBOL"),
    ("caf.nations", "Africa Cup of Nations"), ("concacaf.gold", "Concacaf Gold Cup"), ("uefa.euroq", "UEFA Euro Qualifying"),
    ("afc.cupq", "AFC Asian Cup Qualifiers"), ("fifa.friendly", "International Friendly"),
    # More clubs and cups.
    ("uefa.europa", "UEFA Europa League"), ("afc.champions", "AFC Champions League Elite"), ("ksa.1", "Saudi Pro League"),
    ("por.1", "Primeira Liga"), ("ned.1", "Eredivisie"), ("tur.1", "Süper Lig"), ("uefa.europa.conf", "UEFA Conference League"),
    ("eng.fa", "FA Cup"), ("esp.copa_del_rey", "Copa del Rey"), ("ita.coppa_italia", "Coppa Italia"), ("ger.dfb_pokal", "DFB-Pokal"),
    ("fifa.cwc", "FIFA Club World Cup"), ("fifa.intercontinental_cup", "FIFA Intercontinental Cup"),
]


def get_json(url, tries=3):
    for i in range(tries):
        try:
            req = Request(url, headers={"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip"})
            with urlopen(req, timeout=25) as r:
                raw = r.read()
                if raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------- Iran (football360) ----------------
F360 = "https://football360.ir/api"
IR_TYPES = {"GS": "goal", "PG": "penalty", "OG": "own_goal", "Y1": "yellow", "Y2": "second_yellow",
            "R": "red", "RC": "red", "PM": "penalty_missed", "I": "sub_in", "O": "sub_out", "A": "assist"}


def iran_status(m):
    t = (m.get("status") or {}).get("status_type", "")
    return {"finished": "finished", "inprogress": "live"}.get(t, "postponed" if m.get("is_postponed") else "scheduled")


def iran_details(m, home_id):
    events, videos = [], []
    raw = get_json(f"{F360}/matches/{m['id']}/events/") or []
    raw.sort(key=lambda x: (x.get("minute") or 0, x.get("minute_plus") or 0, x.get("sort_order") or 0))
    assists = {}
    for x in raw:
        sf = ((x.get("event_type") or {}).get("short_form") or "").upper()
        if sf == "A":
            assists[(x.get("minute"), (x.get("team") or {}).get("id"))] = (x.get("player") or {}).get("fullname")
    subs = {}
    for x in raw:
        sf = ((x.get("event_type") or {}).get("short_form") or "").upper()
        kind = IR_TYPES.get(sf)
        team = x.get("team") or {}
        side = "home" if team.get("id") == home_id else "away"
        minute = x.get("minute")
        plus = x.get("minute_plus")
        label = f"{minute}'" + (f"+{plus}" if plus else "") if minute is not None else ""
        player = (x.get("player") or {}).get("fullname")
        media = x.get("media") or []
        if isinstance(media, dict):
            media = [media]
        for md in media:
            if not isinstance(md, dict):
                continue
            if md.get("file") or md.get("cover_image"):
                videos.append({"url": md.get("file"), "image": md.get("cover_image") or md.get("thumbnail"),
                               "title": re.sub(r"\s*@\S+.*$", "", md.get("title") or "").strip()})
        if kind in (None, "assist"):
            continue
        if kind in ("sub_in", "sub_out"):
            key = (minute, side)
            s = subs.setdefault(key, {"minute": label, "type": "sub", "team": side, "player_in": None, "player_out": None})
            s["player_in" if kind == "sub_in" else "player_out"] = player
            if s not in events:
                events.append(s)
            continue
        ev = {"minute": label, "type": kind, "team": side, "player": player}
        if kind == "goal":
            ev["assist"] = assists.get((minute, team.get("id")))
        events.append(ev)
    return events, videos


def iran_lineups(m, home_id, away_id):
    raw = get_json(f"{F360}/matches/{m['id']}/lineups/") or {}
    out = {}
    for tid, side in ((home_id, "home"), (away_id, "away")):
        rows = raw.get(tid) or []
        start, subs = [], []
        for x in rows:
            pl = x.get("player") or {}
            r = {"name": pl.get("fullname"), "num": x.get("number") or pl.get("kit_number"), "pos": x.get("post") or ((pl.get("position") or {}).get("key"))}
            (start if str(x.get("main_player")) == "1" else subs).append(r)
        if start:
            out[side] = {"formation": None, "start": start, "subs": subs}
    return out or None


def collect_iran(start, end, previous):
    data = get_json(f"{F360}/base/v2/competition-trends/{IRAN['trend']}/fixtures/")["data"]
    matches = []
    for m in data:
        ts = m.get("holds_at") or 0
        if not (start.timestamp() <= ts <= end.timestamp()):
            continue
        status = iran_status(m)
        h, a = m["home_team"], m["away_team"]
        mid = "irn-" + m["id"]
        item = {
            "id": mid, "league": IRAN["id"], "date": iso(ts), "status": status,
            "status_text": (m.get("status") or {}).get("title", ""), "minute": m.get("minute") if status == "live" else None,
            "home": {"name": h.get("title"), "logo": h.get("logo"), "score": m.get("home_score")},
            "away": {"name": a.get("title"), "logo": a.get("logo"), "score": m.get("away_score")},
            "round": ((m.get("round_type") or {}).get("display_name")),
            "venue": None, "events": [], "images": [], "videos": [],
            "link": f"https://football360.ir/match/{m['id']}/{m.get('slug') or ''}",
            "lang": "fa",
        }
        old = previous.get(mid)
        if status == "finished" and old and old.get("status") == "finished" and old.get("detail_ok") and "lineups" in old:
            item.update({k: old.get(k) for k in ("events", "images", "videos", "venue", "detail_ok", "lineups")})
        elif status in ("finished", "live"):
            try:
                item["events"], item["videos"] = iran_details(m, h.get("id"))
                try:
                    item["lineups"] = iran_lineups(m, h.get("id"), a.get("id"))
                except Exception as exc:
                    item["lineups"] = None
                    print("iran lineups failed", mid, exc)
                item["images"] = [{"url": v["image"], "caption": v["title"]} for v in item["videos"] if v.get("image")][:8]
                item["detail_ok"] = True
            except Exception as exc:
                print("iran details failed", mid, exc)
            time.sleep(0.4)
        matches.append(item)
    return matches


# ---------------- Foreign (ESPN) ----------------
ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
ESPN_TYPES = {"goal": "goal", "goal---header": "goal", "goal---free-kick": "goal", "penalty---scored": "penalty",
              "own-goal": "own_goal", "yellow-card": "yellow", "red-card": "red", "substitution": "sub",
              "penalty---missed": "penalty_missed", "penalty---saved": "penalty_missed"}


def espn_status(st):
    s = (st.get("type") or {}).get("state")
    if s == "post":
        return "finished"
    if s == "in":
        return "live"
    name = (st.get("type") or {}).get("name", "")
    return "postponed" if "POSTPONED" in name or "CANCELED" in name else "scheduled"


def espn_kind(ev):
    t = (ev.get("type") or {})
    slug = (t.get("type") or "").lower()
    text = (t.get("text") or "").lower()
    if slug in ESPN_TYPES:
        return ESPN_TYPES[slug]
    if "own goal" in text:
        return "own_goal"
    if "penalty" in text and "goal" in text:
        return "penalty"
    if text.startswith("goal"):
        return "goal"
    if "yellow" in text:
        return "yellow"
    if "red" in text:
        return "red"
    if "substitution" in text:
        return "sub"
    return None


def espn_details(league, eid, home_name):
    s = get_json(f"{ESPN_BASE}/{league}/summary?event={eid}")
    events = []
    for ev in s.get("keyEvents") or []:
        kind = espn_kind(ev)
        if not kind:
            continue
        team = ((ev.get("team") or {}).get("displayName")) or ""
        side = "home" if team == home_name else "away"
        names = [((p.get("athlete") or {}).get("displayName")) for p in ev.get("participants") or []]
        label = ((ev.get("clock") or {}).get("displayValue")) or ""
        if kind == "sub":
            m = re.search(r"Substitution, [^.]+\. (.+?) replaces (.+?)\.", ev.get("text") or "")
            events.append({"minute": label, "type": "sub", "team": side,
                           "player_in": m.group(1) if m else (names[0] if names else None),
                           "player_out": m.group(2) if m else (names[1] if len(names) > 1 else None)})
            continue
        item = {"minute": label, "type": kind, "team": side, "player": names[0] if names else None}
        if kind in ("goal", "penalty"):
            m = re.search(r"Assisted by (.+?)(?: with| following|\.)", ev.get("text") or "")
            item["assist"] = m.group(1) if m else (names[1] if kind == "goal" and len(names) > 1 else None)
        events.append(item)
    images, seen = [], set()
    art = s.get("article") or {}
    for im in (art.get("images") or []):
        for cand in [im] + (im.get("peers") or []):
            u = cand.get("url")
            if u and u not in seen and "1296x729" in u:
                seen.add(u)
                images.append({"url": u, "caption": re.sub(r"\s*\[\d+x\d+\]$", "", cand.get("name") or cand.get("caption") or "")})
    for v in s.get("videos") or []:
        u = v.get("thumbnail")
        if u and u not in seen:
            seen.add(u)
            images.append({"url": u, "caption": v.get("headline") or ""})
    lineups = {}
    for t in s.get("rosters") or []:
        side = "home" if ((t.get("team") or {}).get("displayName")) == home_name else "away"
        if t.get("homeAway") in ("home", "away"):
            side = t["homeAway"]
        start, subs = [], []
        for p in t.get("roster") or []:
            r = {"name": (p.get("athlete") or {}).get("displayName"), "num": p.get("jersey"),
                 "pos": (p.get("position") or {}).get("abbreviation"),
                 "place": int(p["formationPlace"]) if str(p.get("formationPlace") or "").isdigit() else None}
            if p.get("subbedIn"): r["in"] = True
            if p.get("subbedOut"): r["out"] = True
            (start if p.get("starter") else subs).append(r)
        start.sort(key=lambda r: r.get("place") or 99)
        if start:
            lineups[side] = {"formation": t.get("formation"), "start": start, "subs": subs}
    venue = (((s.get("gameInfo") or {}).get("venue") or {}).get("fullName"))
    attendance = (s.get("gameInfo") or {}).get("attendance")
    return events, images[:8], venue, attendance, (art.get("headline") or None), (lineups or None)


def collect_espn(league, name, start, end, previous):
    logo, events, seen_ids = None, [], set()
    day = start
    while day.date() <= end.date():
        d = get_json(f"{ESPN_BASE}/{league}/scoreboard?dates={day:%Y%m%d}&limit=100", tries=2)
        if not logo and d.get("leagues"):
            logos = d["leagues"][0].get("logos") or []
            logo = logos[0]["href"] if logos else None
        for e in d.get("events") or []:
            if e["id"] not in seen_ids:
                seen_ids.add(e["id"])
                events.append(e)
        day += timedelta(days=1)
    matches = []
    for e in events:
        c = e["competitions"][0]
        st = c.get("status") or e.get("status") or {}
        status = espn_status(st)
        teams = {t["homeAway"]: t for t in c.get("competitors", [])}
        if "home" not in teams or "away" not in teams:
            continue
        def side(t):
            sc = t.get("score")
            return {"name": t["team"].get("displayName"), "logo": t["team"].get("logo"),
                    "score": int(sc) if status != "scheduled" and str(sc or "").isdigit() else None}
        mid = f"{league}-{e['id']}"
        item = {
            "id": mid, "league": league, "date": e.get("date"), "status": status,
            "status_text": (st.get("type") or {}).get("shortDetail", ""),
            "minute": st.get("displayClock") if status == "live" else None,
            "home": side(teams["home"]), "away": side(teams["away"]),
            "round": None, "venue": (c.get("venue") or {}).get("fullName"),
            "events": [], "images": [], "videos": [],
            "link": f"https://www.espn.com/soccer/match/_/gameId/{e['id']}", "lang": "en",
        }
        old = previous.get(mid)
        if status == "finished" and old and old.get("status") == "finished" and old.get("detail_ok") and "lineups" in old:
            item.update({k: old.get(k) for k in ("events", "images", "venue", "attendance", "headline", "detail_ok", "lineups")})
        elif status in ("finished", "live"):
            try:
                ev, ims, venue, att, head, lu = espn_details(league, e["id"], item["home"]["name"])
                item.update({"events": ev, "images": ims, "venue": venue or item["venue"],
                             "attendance": att, "headline": head, "detail_ok": True, "lineups": lu})
            except Exception as exc:
                print("espn details failed", mid, exc)
            time.sleep(0.3)
        matches.append(item)
    return logo, matches


def main():
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=DAYS_BACK)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = now + timedelta(days=DAYS_AHEAD)
    previous = {}
    if OUT.exists():
        try:
            for lg in json.loads(OUT.read_text(encoding="utf-8")).get("leagues", []):
                for m in lg.get("matches", []):
                    previous[m["id"]] = m
        except Exception:
            pass
    leagues, errors = [], []
    try:
        im = collect_iran(start, end, previous)
        leagues.append({"id": IRAN["id"], "name": IRAN["name"], "logo": IRAN["logo"], "lang": "fa",
                        "source": "football360.ir", "matches": sorted(im, key=lambda m: m["date"])})
    except Exception as exc:
        errors.append({"league": "irn", "error": str(exc)[:200]})
    for code, name in ESPN:
        try:
            logo, ms = collect_espn(code, name, start, end, previous)
            if ms:
                leagues.append({"id": code, "name": name, "logo": logo, "lang": "en", "source": "ESPN",
                                "matches": sorted(ms, key=lambda m: m["date"] or "")})
        except Exception as exc:
            errors.append({"league": code, "error": str(exc)[:200]})
    for i, lg in enumerate(leagues):
        lg["order"] = i + 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"generated_at": now.isoformat().replace("+00:00", "Z"),
                               "window": {"from": start.isoformat().replace("+00:00", "Z"), "to": end.isoformat().replace("+00:00", "Z")},
                               "leagues": leagues, "errors": errors}, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(len(l["matches"]) for l in leagues)
    print(f"leagues={len(leagues)} matches={total} errors={errors}")


if __name__ == "__main__":
    main()
