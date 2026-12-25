#!/usr/bin/env python3
"""Collect recent RSS/Atom news; preserve source links and available feed images."""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import time, urllib.parse

ROOT = Path(__file__).resolve().parents[1]
SOURCES_FILE = ROOT / "sources.json"
OUTPUT_FILE = ROOT / "data" / "news.json"
WINDOW_HOURS = 120  # keep up to 5 days
MAX_PER_SOURCE = 20
ENRICH_BUDGET_SEC = 14 * 60
USER_AGENT = "ShahabNewsCollector/1.1"

def clean(value):
    value = unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()

def tag_name(node):
    return node.tag.rsplit("}", 1)[-1].lower()

def first_text(node, names):
    for item in node.iter():
        if tag_name(item) in names and item.text and item.text.strip():
            return clean(item.text)
    return ""

def find_image(node):
    for item in node.iter():
        tag = tag_name(item)
        attrs = {k.rsplit("}", 1)[-1].lower(): v for k, v in item.attrib.items()}
        candidate = ""
        if tag in {"thumbnail", "content", "enclosure"}:
            mime = attrs.get("type", "").lower()
            candidate = attrs.get("url", "")
            if mime and not mime.startswith("image/"):
                candidate = ""
        elif tag == "link" and attrs.get("rel", "").lower() == "enclosure" and attrs.get("type", "").lower().startswith("image/"):
            candidate = attrs.get("href", "")
        elif tag in {"image_url", "thumbnail_url"} and item.text:
            candidate = item.text.strip()
        if candidate.startswith(("https://", "http://")):
            return candidate
    return None

def parse_date(node):
    for item in node.iter():
        if tag_name(item) not in {"pubdate", "published", "updated", "date", "issued"} or not item.text:
            continue
        raw = item.text.strip()
        try:
            dt = parsedate_to_datetime(raw)
        except Exception:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except Exception:
                continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return None

def canonical_url(url):
    try:
        p = urlsplit(url.strip())
        if p.scheme not in ("http", "https") or not p.netloc:
            return url.strip()
        query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                 if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid", "ocid"}]
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), urlencode(query), ""))
    except Exception:
        return url.strip()

def category_for(title, summary, fallback="other"):
    value = (title + " " + summary).lower()
    rules = [
        ("accounting_tax", ["مالیات", "حسابداری", "تامین اجتماعی", "تأمین اجتماعی", "حق بیمه", "مؤدیان", "حسابرسی", "فرار مالیاتی", "حقوق و دستمزد", "سامانه مودیان", "ارزش افزوده", "اظهارنامه"]),
        ("gold_currency", ["قیمت طلا", "قیمت دلار", "نرخ ارز", "سکه", "gold price", "currency rates"]),
        ("android_games", ["android game", "android games", "google play", "play store", "بازی اندروید", "بازی موبایل"]),
        ("ai", ["artificial intelligence", "generative ai", "openai", "chatgpt", "هوش مصنوعی", "مدل زبانی"]),
        ("fpl", ["fantasy premier league", " fpl ", "فانتزی لیگ برتر"]),
        ("iran_football", ["پرسپولیس", "استقلال", "تراکتور", "سپاهان", "تیم ملی ایران", "لیگ برتر ایران", "فوتبال ایران"]),
        ("world_football", ["premier league", "champions league", "la liga", "bundesliga", "serie a", "لیگ قهرمانان", "لیگ برتر انگلیس", "فوتبال اروپا", "فوتبال جهان"]),
        ("gaming", ["playstation", "xbox", "nintendo", "steam", "gaming industry", "بازی ویدیویی", "صنعت بازی", "گیمینگ"]),
        ("other_sports", ["tennis", "basketball", "formula 1", "olympics", "تنیس", "بسکتبال", "فرمول یک"]),
    ]
    labels = {"gold_currency": "اقتصاد، طلا و ارز", "accounting_tax": "مالیات و حسابداری", "android_games": "بازی‌های اندروید",
              "ai": "هوش مصنوعی", "fpl": "فانتزی لیگ برتر", "iran_football": "فوتبال ایران", "world_football": "فوتبال جهان",
              "gaming": "صنعت بازی", "other_sports": "سایر ورزش‌ها"}
    padded = " " + value + " "
    for category, keywords in rules:
        if any(k in padded for k in keywords):
            return labels.get(category, category)
    return fallback or "other"

FA_RE = re.compile(r"[\u0600-\u06FF]")
MAX_BODY_CHARS = 4000

def is_persian(text):
    return bool(text) and len(FA_RE.findall(text)) > len(text) * 0.3

_GTX_DEAD = {"v": False}

def _translate_chunk(chunk):
    """Google gtx endpoint first; if Google blocks it (429/captcha), use the dict-chrome-ex endpoint."""
    q = urllib.parse.quote(chunk)
    for attempt in range(2):
        if not _GTX_DEAD["v"]:
            try:
                url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=fa&dt=t&q=" + q
                with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
                    data = json.loads(r.read().decode("utf-8"))
                return "".join(seg[0] for seg in data[0] if seg and seg[0])
            except Exception:
                _GTX_DEAD["v"] = True
        try:
            url = "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl=fa&q=" + q
            with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            first = data[0]
            return first[0] if isinstance(first, list) else str(first)
        except Exception:
            time.sleep(2 * (attempt + 1))
    return None

def translate_fa(text):
    """Translate to Persian with Google's free web endpoint; return '' on failure."""
    text = (text or "").strip()
    if not text:
        return ""
    if is_persian(text):
        return text
    out = []
    chunks, buf = [], ""
    for para in text.split("\n"):
        if len(buf) + len(para) > 1500 and buf:
            chunks.append(buf); buf = ""
        buf += para + "\n"
    if buf.strip():
        chunks.append(buf)
    for chunk in chunks:
        piece = _translate_chunk(chunk)
        if piece is None:
            return ""
        out.append(piece)
        time.sleep(0.3)
    return "".join(out).strip()

def translate_batch(texts):
    """Translate many short texts in few requests (joined by newlines). Returns list."""
    out = [""] * len(texts)
    idx = [i for i, t in enumerate(texts) if t and t.strip()]
    for i in list(idx):
        if is_persian(texts[i]):
            out[i] = texts[i]; idx.remove(i)
    group, size = [], 0
    def flush(g):
        if not g:
            return
        joined = "\n".join(texts[i].replace("\n", " ").strip() for i in g)
        res = translate_fa(joined).split("\n")
        res = [r.strip() for r in res if r.strip()]
        if len(res) == len(g):
            for i, r in zip(g, res):
                out[i] = r
        else:
            for i in g:
                out[i] = translate_fa(texts[i])
    for i in idx:
        t = texts[i].replace("\n", " ").strip()
        if size + len(t) > 1400 and group:
            flush(group); group, size = [], 0
        group.append(i); size += len(t) + 1
    flush(group)
    return out

GATE_MARKS = ("Transferring to the website", "در حال انتقال به سایت", "در ﺣﺎل اﻧﺘﻘﺎل")

def is_gate(text):
    """Anti-bot waiting pages (e.g. ISNA/ArvanCloud) are not article text."""
    return any(m in (text or "") for m in GATE_MARKS)

def kw_category(title, summary, _=None):
    r = category_for(title, summary, "__none__")
    return None if r == "__none__" else r

def fetch_body(url):
    """Fetch the article's main text (BBC and other direct links). Google News links are skipped."""
    if "news.google.com" in url:
        return ""
    try:
        import trafilatura
        html = trafilatura.fetch_url(url)
        if not html:
            return ""
        text = trafilatura.extract(html, include_comments=False, include_tables=False) or ""
        if is_gate(text):
            return ""
        return text[:MAX_BODY_CHARS].strip()
    except Exception:
        return ""

def enrich(item):
    if not item.get("body") and not item.get("body_tried"):
        item["body"] = fetch_body(item["url"])
        item["body_tried"] = True
    if not item.get("title_fa"):
        item["title_fa"] = translate_fa(item["title"])
    if not item.get("summary_fa") and item.get("summary"):
        item["summary_fa"] = translate_fa(item["summary"])
    if not item.get("body_fa") and item.get("body"):
        item["body_fa"] = translate_fa(item["body"]).replace("\n", "\n\n")
    return item

def main():
    sources = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    if isinstance(sources, dict):
        sources = sources.get("sources", [])
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=WINDOW_HOURS)
    collected, errors = [], []

    for source in sources:
        feed_url = source.get("url", "")
        source_name = source.get("name") or source.get("title") or feed_url
        fallback = source.get("category", "other")
        only_kw = source.get("only_keywords") or []
        limit = int(source.get("max_items", MAX_PER_SOURCE))
        try:
            request = Request(feed_url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"})
            with urlopen(request, timeout=20) as response:
                root = ET.fromstring(response.read())
            entries = [n for n in root.iter() if tag_name(n) in {"item", "entry"}]
            added = 0
            for entry in entries:
                title = first_text(entry, {"title"})
                link = ""
                for node in entry.iter():
                    if tag_name(node) == "link":
                        attrs = {k.rsplit("}", 1)[-1].lower(): v for k, v in node.attrib.items()}
                        candidate = attrs.get("href") or (node.text or "").strip()
                        if candidate and attrs.get("rel", "alternate") in {"alternate", ""}:
                            link = candidate
                            break
                if not link:
                    link = first_text(entry, {"guid", "id"})
                link = canonical_url(link)
                if not title or not link.startswith(("http://", "https://")):
                    continue
                published = parse_date(entry)
                if published and (published < cutoff or published > now + timedelta(hours=2)):
                    continue
                summary = first_text(entry, {"description", "summary", "encoded", "content"})
                if only_kw and not any(k in title + " " + summary for k in only_kw):
                    continue
                collected.append({
                    "id": hashlib.sha256(link.encode("utf-8")).hexdigest()[:16],
                    "title": title, "url": link, "source": source_name,
                    "published_at": published.isoformat().replace("+00:00", "Z") if published else None,
                    "summary": summary[:1200], "category": fallback, "src_cat": fallback, **({"cat_by": "src"} if only_kw else {}),
                    "image_url": find_image(entry), "status": "needs_review"
                })
                added += 1
                if added >= min(limit, MAX_PER_SOURCE):
                    break
        except Exception as exc:
            errors.append({"source": source_name, "error": str(exc)[:300]})

    # Merge with the previous run so stories stay up to WINDOW_HOURS (5 days).
    previous = {}
    if OUTPUT_FILE.exists():
        try:
            for old in json.loads(OUTPUT_FILE.read_text(encoding="utf-8")).get("items", []):
                previous[old.get("url")] = old
        except Exception:
            pass
    merged = {}
    for item in list(previous.values()) + collected:
        old = merged.get(item["url"]) or previous.get(item["url"]) or {}
        for key in ("title_fa", "summary_fa", "body", "body_fa", "body_tried", "cat_by", "src_cat", "cat_conf", "sum3"):
            if old.get(key) and not item.get(key):
                item[key] = old[key]
        if old.get("cat_by") and item.get("cat_by") == old.get("cat_by"):
            item["category"] = old.get("category", item.get("category"))
        if is_gate(item.get("body")) or is_gate(item.get("body_fa")):
            item["body"] = ""; item["body_fa"] = ""; item["body_tried"] = True
        merged[item["url"]] = item
    renamed = {"حسابداری و مالیات": "مالیات و حسابداری", "طلا و ارز": "اقتصاد، طلا و ارز"}
    for item in merged.values():
        item["category"] = renamed.get(item.get("category"), item.get("category"))
    collected = []
    for item in merged.values():
        ts = item.get("published_at")
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None
        except Exception:
            dt = None
        if dt and dt < cutoff:
            continue
        collected.append(item)

    unique, seen_urls, seen_titles = [], set(), set()
    for item in sorted(collected, key=lambda x: x.get("published_at") or "", reverse=True):
        title_key = re.sub(r"[^\w\u0600-\u06FF]+", "", item["title"].lower())
        if item["url"] in seen_urls or (title_key and title_key in seen_titles):
            continue
        seen_urls.add(item["url"])
        if title_key:
            seen_titles.add(title_key)
        unique.append(item)

    # Light AI categoriser for new items (keywords > URL path > model > source default).
    try:
        from classify import classify
        n = classify(unique, kw_category)
        print(f"Categorised {n} new items")
    except Exception as exc:
        print("categoriser skipped:", exc)

    # Time budget so the Action never hits its timeout; unfinished items are
    # enriched on the next run (translations are kept across runs).
    started = time.monotonic()
    # Pass 1: titles and summaries for every item, batched, so no card stays English.
    need = [it for it in unique if not it.get("title_fa")]
    for it, tr in zip(need, translate_batch([it["title"] for it in need])):
        it["title_fa"] = tr
    need = [it for it in unique if not it.get("summary_fa") and it.get("summary")]
    for it, tr in zip(need, translate_batch([re.sub(r"<[^>]+>", " ", it["summary"])[:400] for it in need])):
        it["summary_fa"] = tr
    print(f"Pass 1 done in {int(time.monotonic() - started)}s")
    # Pass 2: full article bodies with the remaining time.
    for item in unique:
        if time.monotonic() - started > ENRICH_BUDGET_SEC:
            break
        enrich(item)

    # News AI pass: story clusters, importance/top, 3-line summaries, tax alerts (additive fields).
    try:
        from news_ai import run as news_ai_run
        news_ai_run(unique, now)
    except Exception as exc:
        print("news_ai skipped:", exc)

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps({
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "window_hours": WINDOW_HOURS, "count": len(unique),
        "feed_errors": errors, "items": unique
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {len(unique)} unique items; feed errors: {len(errors)}")

if __name__ == "__main__":
    main()
