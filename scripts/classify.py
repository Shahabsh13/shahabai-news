#!/usr/bin/env python3
"""Light AI categoriser: a small multilingual embedding model (runs on the GitHub runner,
cached between runs) compares each new story to example sentences for every category.
Order of trust: strong keywords > URL path hint > model (if confident) > source default."""
from __future__ import annotations
import re

MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MIN_SIM = 0.42      # below this the model is not sure -> keep source default
MIN_MARGIN = 0.05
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

def _load():
    global _model, _proto
    if _model is None:
        from fastembed import TextEmbedding
        import numpy as np
        import os
        _model = TextEmbedding(MODEL, cache_dir=os.environ.get("FASTEMBED_CACHE_PATH", os.path.expanduser("~/.cache/fastembed")))
        cats, texts = [], []
        for c, ex in PROTOS.items():
            if c in KW_ONLY:
                continue
            for t in ex:
                cats.append(c); texts.append(t)
        vec = np.array(list(_model.embed(texts)))
        vec /= np.linalg.norm(vec, axis=1, keepdims=True)
        _proto = (cats, vec)
    return _model, _proto

def path_hint(url):
    p = (url or "").lower()
    for pat, cat in PATH_HINTS:
        if re.search(pat, p):
            return cat
    return None

def classify(items, keyword_fn):
    """items: dicts with title/summary/url/category (source default) and 'src_cat'.
    Sets item['category'] and item['cat_by']. Only items without cat_by are processed."""
    todo = [it for it in items if not it.get("cat_by")]
    if not todo:
        return 0
    rest = []
    for it in todo:
        default = it.get("src_cat") or it.get("category") or "other"
        kw = keyword_fn(it.get("title", ""), it.get("summary", ""), None)
        if kw:
            it["category"], it["cat_by"] = kw, "kw"; continue
        hint = path_hint(it.get("url"))
        if hint:
            it["category"], it["cat_by"] = hint, "url"; continue
        rest.append((it, default))
    if not rest:
        return len(todo)
    try:
        import numpy as np
        model, (cats, P) = _load()
        texts = [(it.get("title", "") + ". " + re.sub(r"<[^>]+>", " ", it.get("summary", ""))[:300]) for it, _ in rest]
        V = np.array(list(model.embed(texts)))
        V /= np.linalg.norm(V, axis=1, keepdims=True)
        S = V @ P.T
        for (it, default), row in zip(rest, S):
            best = {}
            for c, s in zip(cats, row):
                best[c] = max(best.get(c, -1), float(s))
            top = max(best, key=best.get)
            ok = best[top] >= MIN_SIM and (top == default or best[top] - best.get(default, -1) >= MIN_MARGIN)
            it["category"] = top if ok else default
            it["cat_by"] = "ai" if ok else "src"
    except Exception as exc:  # model unavailable -> keep source default, retry next run
        print("classifier unavailable:", exc)
        for it, default in rest:
            it["category"] = default
    return len(todo)
