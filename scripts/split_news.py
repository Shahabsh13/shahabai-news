"""Write data/news-lite.json (no bodies) and data/bodies/<xx>.json shards keyed by item id."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "news.json"
LITE = ROOT / "data" / "news-lite.json"
BDIR = ROOT / "data" / "bodies"
NOTIFY = ROOT / "data" / "notify.json"
FPL = ROOT / "data" / "fpl.json"


def write_notify(d):
    """Small feed for the Android app's notification poller (every 15 min): newest 120 items, titles only,
    plus the next FPL deadline. Keeps the phone's data use to a few KB per check instead of news-lite.json."""
    its = sorted(d.get("items", []), key=lambda i: str(i.get("published_at") or ""), reverse=True)[:120]
    out = {"generated_at": d.get("generated_at"),
           "items": [{"id": str(i.get("id") or ""), "t": i.get("title_fa") or i.get("title") or "", "c": i.get("category") or "",
                      "p": i.get("published_at") or ""} for i in its if i.get("id")]}
    try:
        f = json.loads(FPL.read_text(encoding="utf-8"))
        if f.get("deadline"):
            out["fpl"] = {"next_gw": f.get("next_gw"), "deadline": f.get("deadline")}
    except Exception:
        pass
    NOTIFY.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def main():
    d = json.loads(SRC.read_text(encoding="utf-8"))
    shards = {}
    items = []
    for it in d.get("items", []):
        it = dict(it)
        body_fa = it.pop("body_fa", None)
        body = it.pop("body", None)
        sum3 = it.pop("sum3", None)   # 3-line summary lives with the body to keep lite small
        iid = str(it.get("id") or "")
        text = body_fa or body
        if iid and text:
            rec = {"fa": body_fa} if body_fa else {}
            if body and not body_fa:
                rec["en"] = body
            if sum3:
                rec["sum3"] = sum3
                it["has_sum3"] = True
            shards.setdefault(iid[:2], {})[iid] = rec
            it["has_body"] = True
        items.append(it)
    out = dict(d)
    out["items"] = items
    write_notify(d)
    LITE.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    BDIR.mkdir(parents=True, exist_ok=True)
    keep = set()
    for k, v in shards.items():
        p = BDIR / f"{k}.json"
        p.write_text(json.dumps(v, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        keep.add(p.name)
    for p in BDIR.glob("*.json"):
        if p.name not in keep:
            p.unlink()


if __name__ == "__main__":
    main()
