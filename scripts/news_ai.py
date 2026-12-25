#!/usr/bin/env python3
"""News AI pass (no paid LLM): duplicate clustering, importance score, extractive 3-line
Persian summary and tax-deadline alerts. Runs inside collect_news.py after enrichment and
only ADDS fields to items:

  every item : cluster (id of the story's lead item), imp (0-100)
  lead item  : cluster_size, cluster_src [source names], dups [ids of the other items]
  best ~5/24h: top = true
  with body  : sum3 [up to 3 Persian sentences]  (split_news moves it to bodies; lite gets has_sum3)
  tax items  : tax_alert = true, tax_ref = deadline id from data/tax-deadlines.json (when matched)

Embeddings use the same cached fastembed model as classify.py; vectors are cached on disk
(NEWS_EMB_CACHE, saved by actions/cache) so each run only embeds new text."""
from __future__ import annotations
import hashlib, json, math, os, re, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEADLINES = ROOT / "data" / "tax-deadlines.json"
EMB_CACHE = Path(os.path.expanduser(os.environ.get("NEWS_EMB_CACHE", "~/.cache/news-emb/emb.npz")))

TAX_CAT = "مالیات و حسابداری"
CLUSTER_HOURS = 36
# hybrid score H and lexical part L a story must reach against a cluster (see cluster()):
CLUSTER_H, CLUSTER_L = 0.52, 0.30                  # same category
CLUSTER_H_FAMILY, CLUSTER_L_FAMILY = 0.56, 0.35    # same family (e.g. Iran vs world football)
CLUSTER_H_OTHER, CLUSTER_L_OTHER = 0.60, 0.40      # other category (source defaults are often off)
SUM3_BUDGET_SEC = float(os.environ.get("SUM3_BUDGET_SEC", "180"))
EMB_BUDGET_SEC = float(os.environ.get("EMB_BUDGET_SEC", "300"))
TOP_N = 5

FAMILY = {
    "فوتبال ایران": "sport", "فوتبال جهان": "sport", "فانتزی لیگ برتر": "sport", "سایر ورزش‌ها": "sport",
    "اقتصاد، طلا و ارز": "econ", TAX_CAT: "econ",
    "هوش مصنوعی": "tech", "تکنولوژی و گوشی": "tech", "صنعت بازی": "tech", "بازی‌های اندروید": "tech",
    "سینما و سریال": "culture", "موسیقی": "culture", "مد و پوشاک": "culture",
    "سیاست": "politics", "علم و فضا": "science",
}
# For an accountant in Iran who follows football.
CAT_WEIGHT = {
    TAX_CAT: 1.0, "اقتصاد، طلا و ارز": 0.85, "فوتبال ایران": 0.8, "سیاست": 0.75, "فانتزی لیگ برتر": 0.7,
    "فوتبال جهان": 0.65, "هوش مصنوعی": 0.6, "تکنولوژی و گوشی": 0.55, "علم و فضا": 0.45, "سایر ورزش‌ها": 0.4,
    "صنعت بازی": 0.4, "بازی‌های اندروید": 0.35, "سینما و سریال": 0.35, "موسیقی": 0.3, "مد و پوشاک": 0.25,
}
IRAN_RE = re.compile(r"ایران|تهران|\bIran\b|Tehran", re.I)
URGENT_RE = re.compile(r"فوری|رسمی|بخشنامه|تصویب|ابلاغ|تمدید|اعلام شد|افزایش|کاهش|breaking|official", re.I)
SOFT_RE = re.compile(r"عکس|ویدئو|ویدیو|گزارش تصویری|اینفوگرافیک|\?|؟|quiz|photos|watch:", re.I)
DEADLINE_RE = re.compile(r"مهلت|تمدید|بخشنامه|آخرین فرصت|موعد|ضرب[\s‌]?الاجل|deadline", re.I)
LOW_REP = ("Google News",)   # aggregator feeds: real publisher is in the title suffix


# ---------------------------------------------------------------- helpers
def _clean(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()

def _ts(it):
    v = it.get("published_at")
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None
    except Exception:
        return None

def _text(it):
    return (_clean(it.get("title_fa") or it.get("title")) + ". " + _clean(it.get("summary_fa") or it.get("summary"))[:300]).strip()

def source_name(it):
    """Google News items: take the publisher from 'Headline - Publisher'."""
    s = it.get("source") or ""
    if s.startswith(LOW_REP):
        m = re.search(r"\s[-–—]\s([^-–—]{2,40})$", it.get("title") or "")
        if m:
            return m.group(1).strip()
    return s

def _norm_fa(t):
    t = (t or "").replace("ي", "ی").replace("ك", "ک").replace("أ", "ا").replace("إ", "ا").replace("ؤ", "و").replace("ة", "ه")
    t = t.replace("\u200c", " ").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    return re.sub(r"\s+", " ", t)


class Embedder:
    """fastembed with an on-disk cache keyed by sha1(text)."""
    def __init__(self):
        import numpy as np
        self.np = np
        self.cache, self.dirty = {}, False
        try:
            z = np.load(EMB_CACHE)
            self.cache = dict(zip(z["keys"].tolist(), z["vecs"]))
        except Exception:
            pass
        self.model = None

    def _m(self):
        if self.model is None:
            from classify import get_model
            self.model = get_model()
        return self.model

    @staticmethod
    def key(t):
        return hashlib.sha1(t.encode("utf-8")).hexdigest()[:20]

    def embed(self, texts, budget=None):
        """Returns list of unit vectors (or None where the time budget ran out)."""
        np = self.np
        keys = [self.key(t) for t in texts]
        miss = list(dict.fromkeys(k for k in keys if k not in self.cache))
        if miss:
            by_key = {k: t for k, t in zip(keys, texts)}
            start = time.monotonic()
            for i in range(0, len(miss), 64):
                if budget is not None and time.monotonic() - start > budget:
                    break
                chunk = miss[i:i + 64]
                V = np.asarray(list(self._m().embed([by_key[k] for k in chunk])), dtype="float32")
                V /= np.maximum(np.linalg.norm(V, axis=1, keepdims=True), 1e-9)
                for k, v in zip(chunk, V):
                    self.cache[k] = v.astype("float16")
                self.dirty = True
        return [self.cache[k].astype("float32") if k in self.cache else None for k in keys]

    def save(self, keep_keys=None):
        if not self.dirty and keep_keys is None:
            return
        np = self.np
        keys = [k for k in self.cache if keep_keys is None or k in keep_keys]
        EMB_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = EMB_CACHE.with_suffix(".tmp.npz")
        np.savez(tmp, keys=np.array(keys), vecs=np.stack([self.cache[k] for k in keys]) if keys else np.zeros((0, 384), "float16"))
        os.replace(tmp, EMB_CACHE)


# ---------------------------------------------------------------- 3) clustering
# The MiniLM model alone is too coarse on Persian news (two unrelated football stories often
# score 0.95), so a story pair is scored by a hybrid of
#   S = cosine of mean-centred sentence embeddings (title + summary, Persian text), and
#   L = TF-IDF cosine of the same text (shared names / rare words),
# H = 0.5*S + 0.5*L. Thresholds hand-tuned on the Dec-2026 window (3761 items): pairs in
# the lowest accepted band (H 0.52-0.56, L>=0.30) were ~9/10 the same story.
def _rep(it):
    return 0 if (it.get("source") or "").startswith(LOW_REP) else 1

_TOK_RE = re.compile(r"[\w\u0600-\u06FF]+")

def _tokens(t):
    return [w for w in _TOK_RE.findall(_norm_fa(t).lower()) if len(w) > 1]

def tfidf(texts):
    """Unit-normalised sparse TF-IDF vectors (dicts) plus candidate pairs sharing a rare token."""
    from collections import Counter
    docs = [Counter(_tokens(t)) for t in texts]
    n = max(1, len(docs))
    df = Counter(w for d in docs for w in d)
    vecs = []
    for d in docs:
        v = {w: (1 + math.log(f)) * math.log(n / df[w]) for w, f in d.items()}
        nr = math.sqrt(sum(x * x for x in v.values())) or 1.0
        vecs.append({w: x / nr for w, x in v.items()})
    post = {}
    rare = max(3, int(0.05 * n))
    for i, d in enumerate(docs):
        for w in d:
            if df[w] <= rare:
                post.setdefault(w, []).append(i)
    return vecs, post

def lex_sim(vecs, i, j):
    a, b = vecs[i], vecs[j]
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0.0) for w, x in a.items())

def cluster(items, vecs):
    """Greedy average-link clustering in time order. vecs[i] may be None (not embedded)."""
    np = __import__("numpy")
    for it in items:
        for k in ("cluster", "cluster_size", "cluster_src", "dups"):
            it.pop(k, None)
    n = len(items)
    ok = [v is not None for v in vecs]
    E = np.zeros((n, 384), "float32")
    if any(ok):
        E[ok] = np.stack([v for v in vecs if v is not None])
        E[ok] -= E[ok].mean(0)
        E /= np.maximum(np.linalg.norm(E, axis=1, keepdims=True), 1e-9)
    lex, post = tfidf([_text(it) for it in items])
    ts = [_ts(it) for it in items]
    # candidate neighbours: share a rare token and are within the time window
    win = CLUSTER_HOURS * 3600
    nb = [set() for _ in range(n)]
    for ids in post.values():
        if len(ids) > 1:
            for a in ids:
                nb[a].update(ids)
    order = sorted(range(n), key=lambda i: ts[i] or datetime.min.replace(tzinfo=timezone.utc))
    of = {}          # item index -> cluster dict
    clusters = []
    for i in order:
        cat, best, best_h = items[i].get("category"), None, 0.0
        if ok[i] and ts[i] is not None:
            seen = set()
            for j in nb[i]:
                c = of.get(j)
                if c is None or id(c) in seen:
                    continue
                seen.add(id(c))
                if (ts[i] - c["t0"]).total_seconds() > win:
                    continue
                if c["cat"] == cat:
                    need_h, need_l = CLUSTER_H, CLUSTER_L
                elif FAMILY.get(c["cat"]) and FAMILY.get(c["cat"]) == FAMILY.get(cat):
                    need_h, need_l = CLUSTER_H_FAMILY, CLUSTER_L_FAMILY
                else:
                    need_h, need_l = CLUSTER_H_OTHER, CLUSTER_L_OTHER
                # across sources only: a source's own follow-ups (e.g. hourly gold prices)
                # are not the same story; they may still join via another source's item
                mem = [m for m in c["members"] if ok[m] and items[m].get("source") != items[i].get("source")]
                if not mem:
                    continue
                s = float(np.mean(E[mem] @ E[i]))
                l = sum(lex_sim(lex, i, m) for m in mem) / len(mem)
                h = 0.5 * s + 0.5 * l
                if h >= need_h and l >= need_l and h > best_h:
                    best, best_h = c, h
        if best is None:
            best = {"members": [], "t0": ts[i] or datetime.min.replace(tzinfo=timezone.utc), "cat": cat}
            clusters.append(best)
        best["members"].append(i)
        of[i] = best
    for c in clusters:
        mem = [items[i] for i in c["members"]]
        # lead: reputable source first, then has a body, then fuller summary, then earliest
        lead = min(mem, key=lambda it: (-_rep(it), -bool(it.get("body_fa") or it.get("body")),
                                        -(len(it.get("summary_fa") or it.get("summary") or "") // 80),
                                        it.get("published_at") or "9"))
        for it in mem:
            it["cluster"] = lead["id"]
        srcs = list(dict.fromkeys(source_name(it) for it in [lead] + [m for m in mem if m is not lead]))
        if len(mem) > 1:
            lead["cluster_size"] = len(mem)
            lead["cluster_src"] = srcs
            lead["dups"] = [it["id"] for it in mem if it is not lead]
        lead["_nsrc"] = len(srcs)
    return clusters


# ---------------------------------------------------------------- 6) tax alerts
_PHRASES = [  # deadline id prefix -> phrases (any) that must appear in the story
    ("payroll-tax", ["مالیات حقوق"]),
    ("ssi-list", ["لیست بیمه", "لیست حق بیمه", "حق بیمه کارفرما", "پرداخت حق بیمه", "ارسال لیست"]),
    ("einvoice", ["صورتحساب الکترونیکی", "صورتحساب", "سامانه مودیان"]),
    ("vat", ["ارزش افزوده"]),
    ("buyer-react", ["کارپوشه", "سامانه واکنش", "واکنش خریدار"]),
    ("art169", ["ماده 169", "معاملات فصلی"]),
    ("return-mashaghel", ["صاحبان مشاغل", "اظهارنامه مشاغل", "مالیات مشاغل", "اظهارنامه مالیاتی مشاغل"]),
    ("return-ejare", ["اجاره"]),
    ("return-hoghooghi", ["اشخاص حقوقی"]),
]
_PERIODS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
            "بهار", "تابستان", "پاییز", "زمستان"]

def load_deadlines():
    try:
        return json.loads(DEADLINES.read_text(encoding="utf-8")).get("items", [])
    except Exception:
        return []

def _phrases_for(d):
    for pre, ph in _PHRASES:
        if d.get("id", "").startswith(pre):
            return [_norm_fa(p) for p in ph]
    # unknown kind: the first 3 content words of the title
    words = [w for w in _norm_fa(d.get("title", "")).split() if len(w) > 3 and not re.match(r"\d", w)]
    return [" ".join(words[:2])] if len(words) >= 2 else []

def match_deadline(text, pub, deadlines):
    """Best deadline whose phrase appears in text and whose date is near the story."""
    t = _norm_fa(text)
    best = None
    for d in deadlines:
        try:
            dd = datetime.fromisoformat(d["date"]).replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if pub and not (pub - timedelta(days=20) <= dd <= pub + timedelta(days=75)):
            continue
        ph = _phrases_for(d)
        if not ph or not any(p and p in t for p in ph):
            continue
        if d.get("id", "").startswith("return-ejare") and "اظهارنامه" not in t:
            continue
        if d.get("id", "").startswith("ssi-list") and "تکمیلی" in t:
            continue          # supplementary health insurance is not the monthly insurance list
        title = _norm_fa(d.get("title", ""))
        words = set(re.findall(r"[\w\u0600-\u06FF]+", t))
        d_per = {p for p in _PERIODS if p in title.split()}
        t_per = {p for p in _PERIODS if (p in words and p not in ("تیر", "مهر")) or re.search(p + r"\s?(ماه|1[34]\d\d)", t)}
        if d_per and t_per and not (d_per & t_per):
            continue          # story names another month/season than this deadline
        period = bool(d_per & t_per)
        score = (2 if period else 0) - abs((dd - pub).days if pub else 0) / 100.0
        if best is None or score > best[0]:
            best = (score, d, period)
    return best

def tax_alerts(items, deadlines):
    for it in items:
        it.pop("tax_alert", None); it.pop("tax_ref", None)
        if it.get("category") != TAX_CAT:
            continue
        text = " ".join([it.get("title_fa") or "", it.get("title") or "", it.get("summary_fa") or it.get("summary") or ""])
        word = bool(DEADLINE_RE.search(_norm_fa(text)))
        m = match_deadline(text, _ts(it), deadlines)
        if m and (word or m[2]):
            it["tax_alert"], it["tax_ref"] = True, m[1]["id"]
        elif word:
            it["tax_alert"] = True


# ---------------------------------------------------------------- 4) importance
def importance(items, now):
    byid = {it["id"]: it for it in items}
    for it in items:
        lead = byid.get(it.get("cluster")) or it
        nsrc = lead.get("_nsrc", 1)
        c = min(1.0, (nsrc - 1) / 4.0)
        t = _ts(it)
        age = max(0.0, (now - t).total_seconds() / 3600) if t else 72.0
        fresh = math.exp(-age / 18.0)
        w = CAT_WEIGHT.get(it.get("category"), 0.3)
        title = (it.get("title_fa") or "") + " " + (it.get("title") or "")
        sig = 0.0
        if IRAN_RE.search(title):
            sig += 6
        if URGENT_RE.search(title):
            sig += 5
        if SOFT_RE.search(title):
            sig -= 8
        if it.get("tax_alert"):
            sig += 10
        if it.get("body_fa") or it.get("body"):
            sig += 3
        it["imp"] = int(round(max(0.0, min(100.0, 30 * c + 25 * fresh + 32 * w + sig))))

def pick_top(items, now, n=TOP_N):
    for it in items:
        it.pop("top", None)
    day = now - timedelta(hours=24)
    pool = [it for it in items if it.get("cluster", it["id"]) == it["id"] and (_ts(it) or day) > day]
    pool.sort(key=lambda it: -it.get("imp", 0))
    chosen, used = [], {}
    for cap in (1, 2):
        for it in pool:
            if len(chosen) >= n:
                break
            if it in chosen or used.get(it.get("category"), 0) >= cap:
                continue
            chosen.append(it); used[it.get("category")] = used.get(it.get("category"), 0) + 1
    for it in chosen:
        it["top"] = True
    return chosen


# ---------------------------------------------------------------- 5) 3-line summary
FA_RE = re.compile(r"[\u0600-\u06FF]")
_LEAD_RE = re.compile(r"^(به گزارش [^،,:]{0,70}[،,:]\s*|[^\s:،]{2,25}\s?[:：]\s+)")

def _persian(t):
    return bool(t) and len(FA_RE.findall(t)) > len(t) * 0.3

_JUNK_RE = re.compile(r"صفحه اصلی|برچسب|سایت‌خوان|بازتاب‌دهنده اخبار|کد خبر|نظرات|اشتراک‌گذاری|اشتراک گذاری|بیشتر بخوانید|مطالب مرتبط|\||http|www\.|@")

def sentences(body, title=""):
    parts = []
    for line in re.split(r"\n+", body or ""):
        line = line.strip()
        # a short line without sentence punctuation is a headline/link list, not article text
        if len(line) < 120 and not re.search(r"[.!؟?»]$", line):
            continue
        parts.extend(re.split(r"(?<=[.!؟?])\s+", line))
    tnorm = _norm_fa(title).strip(" .")
    out, seen = [], set()
    for p in parts:
        p = _LEAD_RE.sub("", p.strip()).strip()
        if len(p) < 30 or len(p) > 400 or not _persian(p) or _JUNK_RE.search(p):
            continue
        n = _norm_fa(p).strip(" .")
        if n in seen or (tnorm and (n == tnorm or n in tnorm or (len(tnorm) > 20 and tnorm in n and len(n) < len(tnorm) + 15))):
            continue
        seen.add(n); out.append(p)
        if len(out) >= 30:
            break
    return out

def summarise(items, emb, budget=SUM3_BUDGET_SEC):
    np = emb.np
    start = time.monotonic()
    done = 0
    for it in items:
        if it.get("sum3") is not None:
            continue
        body = it.get("body_fa") or (it.get("body") if _persian(it.get("body")) else "")
        if not body:
            continue
        if time.monotonic() - start > budget:
            break
        sents = sentences(body, it.get("title_fa") or it.get("title") or "")
        if len(sents) <= 3:
            it["sum3"] = sents
            done += 1
            continue
        V = emb.embed(sents)
        if any(v is None for v in V):
            break
        V = np.stack(V)
        cen = V.mean(0); cen /= max(np.linalg.norm(cen), 1e-9)
        score = V @ cen + np.array([0.04 if k == 0 else 0.02 if k < 3 else 0 for k in range(len(sents))])
        picked = []
        for k in np.argsort(-score):
            if all(float(V[k] @ V[j]) < 0.85 for j in picked):
                picked.append(int(k))
            if len(picked) == 3:
                break
        it["sum3"] = [sents[k] for k in sorted(picked)]
        done += 1
    return done


# ---------------------------------------------------------------- driver
def run(items, now=None):
    now = now or datetime.now(timezone.utc)
    t0 = time.monotonic()
    report = {}
    try:
        tax_alerts(items, load_deadlines())
        report["tax_alert"] = sum(1 for it in items if it.get("tax_alert"))
    except Exception as exc:
        print("tax alerts skipped:", exc)
    emb = None
    try:
        emb = Embedder()
        texts = [_text(it) for it in items]
        vecs = emb.embed(texts, budget=EMB_BUDGET_SEC)
        clusters = cluster(items, vecs)
        report["clusters_multi"] = sum(1 for c in clusters if len(c["members"]) > 1)
        report["not_embedded"] = sum(v is None for v in vecs)
    except Exception as exc:
        print("clustering skipped:", exc)
        for it in items:
            it.setdefault("cluster", it["id"])
    try:
        importance(items, now)
        report["top"] = [it["id"] for it in pick_top(items, now)]
    except Exception as exc:
        print("importance skipped:", exc)
    if emb is not None:
        try:
            report["sum3_new"] = summarise(items, emb)
        except Exception as exc:
            print("summaries skipped:", exc)
        try:  # keep only headline vectors the current items still use
            keep = {Embedder.key(_text(it)) for it in items}
            emb.save(keep_keys=keep)
        except Exception as exc:
            print("embedding cache not saved:", exc)
    for it in items:
        it.pop("_nsrc", None)
    report["sec"] = round(time.monotonic() - t0, 1)
    print("news_ai:", json.dumps(report, ensure_ascii=False))
    return report


if __name__ == "__main__":  # local run: python scripts/news_ai.py [in.json] [out.json]
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "news.json"
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src
    d = json.loads(src.read_text(encoding="utf-8"))
    gen = d.get("generated_at")
    try:
        now = datetime.fromisoformat(gen.replace("Z", "+00:00"))
    except Exception:
        now = None
    run(d["items"], now)
    dst.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
