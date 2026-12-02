#!/usr/bin/env python3
"""Iran gold and currency prices from tgju.org's public ajax feed -> data/prices.json.
Prices are converted from rial to toman (÷10). Ounce, silver and bitcoin stay in USD."""
from __future__ import annotations
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

OUT = Path(__file__).resolve().parent.parent / "data" / "prices.json"
ITEMS = [  # key, Persian label, group, unit
    ("price_dollar_rl", "دلار آمریکا", "ارز", "toman"),
    ("price_eur", "یورو", "ارز", "toman"),
    ("price_gbp", "پوند انگلیس", "ارز", "toman"),
    ("price_aed", "درهم امارات", "ارز", "toman"),
    ("price_try", "لیر ترکیه", "ارز", "toman"),
    ("crypto-tether-irr", "تتر", "ارز", "toman"),
    ("sekee", "سکه امامی", "سکه", "toman"),
    ("sekeb", "سکه بهار آزادی", "سکه", "toman"),
    ("nim", "نیم سکه", "سکه", "toman"),
    ("rob", "ربع سکه", "سکه", "toman"),
    ("geram18", "طلای ۱۸ عیار (گرم)", "طلا", "toman"),
    ("geram24", "طلای ۲۴ عیار (گرم)", "طلا", "toman"),
    ("mesghal", "مثقال طلا", "طلا", "toman"),
    ("ons", "انس طلا", "جهانی", "usd"),
    ("silver", "انس نقره", "جهانی", "usd"),
    ("crypto-bitcoin", "بیت‌کوین", "جهانی", "usd"),
]

def num(s):
    return float(str(s).replace(",", "")) if s not in (None, "") else None

def main():
    req = Request("https://call1.tgju.org/ajax.json", headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.tgju.org/"})
    with urlopen(req, timeout=30) as r:
        cur = json.loads(r.read().decode("utf-8"))["current"]
    items = []
    for key, label, group, unit in ITEMS:
        v = cur.get(key)
        if not v:
            continue
        p, d = num(v.get("p")), num(v.get("d"))
        if p is None:
            continue
        if unit == "toman":
            p, d = round(p / 10), round((d or 0) / 10)
        dp = float(v.get("dp") or 0)
        sign = -1 if v.get("dt") == "low" else 1
        items.append({"key": key, "label": label, "group": group, "unit": unit, "price": p,
                      "change": sign * (d or 0), "change_pct": sign * dp, "updated_at": v.get("ts")})
    if not items:
        raise SystemExit("no prices parsed")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                               "source": "tgju.org", "source_url": "https://www.tgju.org/",
                               "items": items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"saved {len(items)} prices")

if __name__ == "__main__":
    main()
