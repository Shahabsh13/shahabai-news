#!/usr/bin/env python3
"""Light AI categoriser: a small multilingual embedding model (runs on the GitHub runner,
cached between runs) compares each new story to example sentences for every category.
Order of trust: reader feedback (exact id/url) > strong keywords > URL path hint >
model (if confident) > source default.

Confidence fallback (v2): the model's answer is used only when its best category similarity
is >= MIN_SIM *and* beats the runner-up category by >= MIN_MARGIN; otherwise the source's
own category (src_cat) is kept. Tuned Dec 2026 on two sets: items labelled by keywords/URL
(n=1187): old rule 0.810 -> 0.817; a hand-labelled random sample of items the model/source
decide (n=110): old rule 0.764 -> 0.845 (source default alone 0.745, model alone 0.700).
Every item gets cat_conf (0-1): kw 0.95, url 0.9, user 1.0, model = logistic fit of
(similarity, margin) on the same labelled set, source fallback = 0.75 (measured 0.75-0.82).

Reader feedback: data/cat-feedback.json, a list of {id|url, title, cat}. Exact id/url
matches are forced (cat_by "user"); every entry also becomes an extra, weighted prototype."""
from __future__ import annotations
import json, math, os, re
from pathlib import Path

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MIN_SIM = 0.26      # tuned: best prototype similarity must reach this ...
MIN_MARGIN = 0.08   # ... and beat the 2nd-best category by this much, else keep src_cat
CONF_W = (-1.657, 3.666, 8.283)   # logistic(b0 + b1*sim + b2*margin) = P(model is right)
CONF_FIXED = {"user": 1.0, "kw": 0.95, "url": 0.9, "src": 0.75, "ai": 0.7}  # "ai" only for legacy items
FB_WEIGHT = 1.05    # reader-feedback prototypes are real headlines: slightly favoured
FB_MIN_SIM = 0.70   # a feedback prototype alone may pick a keyword-only category only above this
FB_MAX = 400        # newest N feedback entries are used
FEEDBACK_FILE = Path(__file__).resolve().parent.parent / "data" / "cat-feedback.json"
KW_ONLY = {"فانتزی لیگ برتر", "بازی‌های اندروید", "مالیات و حسابداری"}  # too narrow for the model; keywords/source only   # best must beat the source default by this much to replace it

PROTOS = {
    "فوتبال ایران": [
        "لیگ برتر فوتبال ایران؛ پرسپولیس، استقلال، سپاهان و تراکتور",
        "سرمربی و بازیکنان تیم‌های باشگاهی فوتبال ایران و فدراسیون فوتبال",
        "تیم ملی فوتبال ایران و نقل و انتقالات لیگ ایران",
        "گل و خلاصه بازی ذوب‌آهن، فولاد، گل‌گهر و نساجی در لیگ برتر",
    ],
    "فوتبال جهان": [
        "Premier League, La Liga, Serie A, Bundesliga and Champions League football",
        "بارسلونا، رئال مادرید، منچستر یونایتد، لیورپول و بایرن مونیخ",
        "سرمربی و ستاره فوتبال اروپا و نقل و انتقالات باشگاه‌های اروپایی",
        "مهاجم سابق تاتنهام و بازیکن تیم ملی اسپانیا",
    ],
    "فانتزی لیگ برتر": [
        "Fantasy Premier League tips, captain picks, transfers and gameweek deadline",
        "فانتزی لیگ برتر انگلیس، انتخاب کاپیتان و ترانسفر هفته",
    ],
    "سایر ورزش‌ها": [
        "والیبال، بسکتبال، کشتی، تنیس، وزنه‌برداری، هندبال و شطرنج",
        "Formula 1, tennis, NBA basketball, Olympics and athletics",
        "مسابقات قهرمانی جهان و آسیا در رشته‌های ورزشی غیر از فوتبال",
    ],
    "اقتصاد، طلا و ارز": [
        "قیمت دلار، طلا، سکه و نرخ ارز در بازار",
        "بورس تهران، تورم، بانک مرکزی و اقتصاد ایران",
        "قیمت نفت، گاز، انرژی و تجارت جهانی",
        "بیت‌کوین و رمزارزها و بازارهای مالی",
    ],
    "مالیات و حسابداری": [
        "سازمان امور مالیاتی، اظهارنامه مالیاتی، مالیات بر ارزش افزوده و سامانه مودیان",
        "حسابداری، حسابرسی، بیمه تامین اجتماعی و حقوق و دستمزد",
    ],
    "سیاست": [
        "رئیس‌جمهور، مجلس، دولت و وزیر خارجه؛ دیدار و مذاکرات دیپلماتیک",
        "احزاب سیاسی، انتخابات، قوه قضاییه و سیاست داخلی",
        "جنگ، تحریم، نیروهای نظامی و روابط بین‌الملل",
    ],
    "هوش مصنوعی": [
        "Artificial intelligence, OpenAI, ChatGPT, Gemini, Claude and large language models",
        "هوش مصنوعی، مدل زبانی، چت‌بات و یادگیری ماشین",
    ],
    "تکنولوژی و گوشی": [
        "گوشی هوشمند سامسونگ، آیفون اپل، شیائومی و معرفی گجت",
        "Smartphones, laptops, chips, Nvidia, apps and tech companies",
        "اینترنت، اپلیکیشن، پردازنده، لپ‌تاپ و فناوری اطلاعات",
    ],
    "علم و فضا": [
        "ناسا، فضا، مریخ، ستاره‌شناسی و کهکشان",
        "پژوهش علمی تازه درباره سلامت، مغز، روان‌شناسی و پزشکی",
        "Scientific study, biology, physics, climate and medical research",
        "دانشگاه، وزارت علوم، کنکور و آزمون دکتری",
    ],
    "صنعت بازی": [
        "PlayStation, Xbox, Nintendo, Steam and new video game releases",
        "بازی ویدیویی، استودیوی بازی‌سازی و صنعت گیم",
    ],
    "بازی‌های اندروید": [
        "Best new Android mobile games on Google Play",
        "بازی موبایل و بازی‌های اندروید",
    ],
    "سینما و سریال": [
        "فیلم سینمایی، سریال، بازیگر، کارگردان و جشنواره فیلم",
        "Movies, TV series, Netflix, box office and Hollywood actors",
    ],
    "موسیقی": [
        "خواننده، آلبوم، کنسرت و موسیقی",
        "Music album, singer, band, concert tour and Grammy",
    ],
    "مد و پوشاک": [
        "مد، لباس، برند پوشاک، طراح مد و استایل",
        "Fashion week, designers, clothing brands and style trends",
    ],
}

# URL path words that say a lot about the topic.
PATH_HINTS = [
    (r"/(human-science|science|health|medicine|space|astronomy)/", "علم و فضا"),
    (r"/(mobile|smartphone|gadget|hardware|tech)/", "تکنولوژی و گوشی"),
    (r"/(ai|artificial-intelligence)/", "هوش مصنوعی"),
    (r"/(game|games|gaming)/", "صنعت بازی"),
    (r"/(cinema|movie|movies|series|film|tv)/", "سینما و سریال"),
    (r"/(music)/", "موسیقی"),
    (r"/(economy|business|finance|market)/", "اقتصاد، طلا و ارز"),
    (r"/(politics|political)/", "سیاست"),
]

_model = None
_proto = None

def _norm(V):
    import numpy as np
    V = np.asarray(V, dtype="float32")
    return V / np.maximum(np.linalg.norm(V, axis=1, keepdims=True), 1e-9)

def get_model():
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(MODEL, cache_dir=os.environ.get("FASTEMBED_CACHE_PATH", os.path.expanduser("~/.cache/fastembed")))
    return _model

def _load():
    global _proto
    model = get_model()
    if _proto is None:
        cats, texts = [], []
        for c, ex in PROTOS.items():
            if c in KW_ONLY:
                continue
            for t in ex:
                cats.append(c); texts.append(t)
        _proto = (cats, _norm(list(model.embed(texts))))
    return model, _proto

def path_hint(url):
    p = (url or "").lower()
    for pat, cat in PATH_HINTS:
        if re.search(pat, p):
            return cat
    return None

def load_feedback(path=FEEDBACK_FILE):
    """Valid feedback entries (newest last). Unknown categories are ignored."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(raw, dict):
        raw = raw.get("items", [])
    out = []
    for e in raw if isinstance(raw, list) else []:
        if isinstance(e, dict) and e.get("cat") in PROTOS and (e.get("id") or e.get("url") or e.get("title")):
            out.append(e)
    return out[-FB_MAX:]

def apply_feedback(items, feedback):
    """Force exact id/url corrections on every run. Returns number of items changed."""
    by_id = {str(e["id"]): e["cat"] for e in feedback if e.get("id")}
    by_url = {str(e["url"]).rstrip("/"): e["cat"] for e in feedback if e.get("url")}
    n = 0
    for it in items:
        cat = by_id.get(str(it.get("id"))) or by_url.get(str(it.get("url") or "").rstrip("/"))
        if cat:
            n += it.get("category") != cat or it.get("cat_by") != "user"
            it["category"], it["cat_by"], it["cat_conf"] = cat, "user", 1.0
    return n

def _feedback_protos(model, feedback, items):
    """Embed feedback headlines (title given, or looked up from the item it points at)."""
    titles = {}
    for it in items:
        t = it.get("title_fa") or it.get("title")
        if t:
            titles[str(it.get("id"))] = t
            titles[str(it.get("url") or "").rstrip("/")] = t
    cats, texts = [], []
    for e in feedback:
        t = e.get("title") or titles.get(str(e.get("id"))) or titles.get(str(e.get("url") or "").rstrip("/"))
        if t:
            cats.append(e["cat"]); texts.append(str(t)[:300])
    if not texts:
        return [], None
    return cats, _norm(list(model.embed(texts)))

def model_conf(sim, margin):
    b0, b1, b2 = CONF_W
    return round(1 / (1 + math.exp(-(b0 + b1 * sim + b2 * margin))), 3)

def decide(scores, default):
    """scores: {category: similarity}. Returns (category, cat_by, cat_conf)."""
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top, sim = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else -1.0
    margin = sim - second
    if sim >= MIN_SIM and margin >= MIN_MARGIN:
        return top, "ai", model_conf(sim, margin)
    return default, "src", CONF_FIXED["src"]

def classify(items, keyword_fn, feedback=None):
    """items: dicts with title/summary/url/category (source default) and 'src_cat'.
    Sets item['category'], item['cat_by'], item['cat_conf']. Only items without cat_by are
    run through keywords/model; reader feedback is re-applied to every item each run."""
    if feedback is None:
        feedback = load_feedback()
    apply_feedback(items, feedback)
    # new items, plus (once) model decisions made by the old v1 rule, recognisable by having no cat_conf
    todo = [it for it in items if not it.get("cat_by") or (it.get("cat_by") == "ai" and "cat_conf" not in it)]
    rest = []
    for it in todo:
        default = it.get("src_cat") or it.get("category") or "other"
        kw = keyword_fn(it.get("title", ""), it.get("summary", ""), None)
        if kw:
            it["category"], it["cat_by"], it["cat_conf"] = kw, "kw", CONF_FIXED["kw"]; continue
        hint = path_hint(it.get("url"))
        if hint:
            it["category"], it["cat_by"], it["cat_conf"] = hint, "url", CONF_FIXED["url"]; continue
        rest.append((it, default))
    if rest:
        try:
            import numpy as np
            model, (cats, P) = _load()
            fcats, FP = _feedback_protos(model, feedback, items)
            texts = [(it.get("title", "") + ". " + re.sub(r"<[^>]+>", " ", it.get("summary", ""))[:300]) for it, _ in rest]
            V = _norm(list(model.embed(texts)))
            S = V @ P.T
            FS = V @ FP.T if FP is not None else None
            for k, ((it, default), row) in enumerate(zip(rest, S)):
                best = {}
                for c, s in zip(cats, row):
                    best[c] = max(best.get(c, -1.0), float(s))
                if FS is not None:
                    for c, s in zip(fcats, FS[k]):
                        s = float(s)
                        if c in KW_ONLY and s < FB_MIN_SIM:
                            continue
                        best[c] = max(best.get(c, -1.0), min(1.0, s * FB_WEIGHT))
                it["category"], it["cat_by"], it["cat_conf"] = decide(best, default)
        except Exception as exc:  # model unavailable -> keep source default, retry next run
            print("classifier unavailable:", exc)
            for it, default in rest:
                it["category"] = default
                it.pop("cat_by", None)
                it["cat_conf"] = 0.5
    # Items classified by older versions carry no confidence yet.
    for it in items:
        if "cat_conf" not in it:
            it["cat_conf"] = CONF_FIXED.get(it.get("cat_by"), 0.5)
    return len(todo)
