"""Tutorial videos for every topic: YouTube search, ranked, cached in MySQL (table topic_videos).

No API key needed: reads the public YouTube search results page (the same page a browser gets) and parses its
embedded JSON. Results are ranked for learning: trusted teaching channels first, lesson-length videos (not
Shorts, not 6-hour courses), title matches the topic, newer videos for fast-moving GenAI/cloud topics.
English and Hindi picks are kept separately. If YouTube changes its page, search() returns [] and the app
falls back to a plain "Search on YouTube" link.
"""
import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request

import db

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
KEEP_EN, KEEP_HI = 4, 3
MIN_SCORE = 6.0          # below this a pick is junk: show fewer videos (plus a YouTube search link)
STALE_DAYS = 45
_net_lock = threading.Lock()
_last_call = [0.0]
_failed = {}            # topic_id -> time of last failed fetch (don't hammer YouTube)

# Channels known for clear teaching (lower-case, matched as substring of the channel name)
TRUSTED = (
    "corey schafer", "freecodecamp", "keith galli", "3blue1brown", "statquest", "krish naik", "campusx",
    "andrej karpathy", "sentdex", "data school", "codebasics", "aladdin persson", "patrick loeber",
    "python engineer", "deeplearningai", "stanford online", "aws events", "amazon web services", "ibm technology",
    "google cloud tech", "anthropic", "hugging face", "techworld with nana", "programming with mosh",
    "chai aur code", "codewithharry", "apna college", "ritvikmath", "sebastian raschka", "umar jamil",
    "james briggs", "sam witteveen", "greg kamradt", "dave ebbelaar", "tech with tim", "neuralnine",
    "luis serrano", "serrano.academy", "zedstatistics", "khan academy", "mit opencourseware", "nicholas renotte",
    "alex the analyst", "rob mulla", "mlops community", "abhishek thakur", "ai engineer", "pinecone",
    "langchain", "llamaindex", "weaviate", "jeremy howard", "yannic kilcher", "edureka", "simplilearn",
    "gate smashers", "5 minutes engineering", "code basics", "sundas khalid", "be a better dev",
)

# A short, searchable query per study_plan id (the topic titles are too long to search well).
QUERIES = {
    1: "python virtual environment venv jupyter notebook vs code setup", 2: "python list comprehension lambda args kwargs",
    3: "python file handling json exception handling modules", 4: "python oop classes dunder methods dataclasses",
    5: "git and github tutorial for beginners", 6: "numpy arrays vs python lists vectorization",
    7: "numpy indexing slicing reshape boolean mask", 8: "numpy broadcasting explained",
    9: "numpy aggregation random linear algebra tutorial", 10: "pandas series dataframe read csv excel sql",
    11: "pandas loc iloc query filtering", 12: "pandas data cleaning missing values duplicates",
    13: "pandas groupby merge pivot table", 14: "pandas datetime time series tutorial",
    15: "matplotlib tutorial line bar scatter histogram", 16: "seaborn tutorial statistical plots",
    17: "exploratory data analysis python pandas", 18: "eda project python indian dataset",
    19: "vectors dot product cosine similarity", 20: "matrix multiplication neural network explained",
    21: "eigenvectors eigenvalues intuition", 22: "derivatives intuition for machine learning",
    23: "gradient chain rule partial derivatives machine learning", 24: "gradient descent from scratch python numpy",
    25: "descriptive statistics mean median variance percentile", 26: "bayes theorem conditional probability",
    27: "normal binomial distribution sampling explained", 28: "hypothesis testing p value",
    29: "what is machine learning supervised unsupervised", 30: "bias variance overfitting underfitting",
    31: "linear regression scikit-learn python", 32: "regression metrics mae mse rmse r2",
    33: "logistic regression explained", 34: "knn naive bayes classifier explained",
    35: "confusion matrix precision recall f1 roc auc", 36: "imbalanced dataset smote class weight",
    37: "decision tree explained gini entropy", 38: "random forest bagging explained",
    39: "xgboost lightgbm gradient boosting explained", 40: "shap values feature importance explained",
    41: "one hot encoding feature scaling sklearn", 42: "feature engineering feature selection machine learning",
    43: "sklearn pipeline columntransformer", 44: "cross validation hyperparameter tuning gridsearchcv optuna",
    45: "k means clustering elbow method", 46: "hierarchical clustering dbscan explained",
    47: "pca principal component analysis explained", 48: "isolation forest anomaly detection",
    49: "end to end machine learning project customer churn", 50: "deploy machine learning model fastapi",
    51: "perceptron neuron activation function explained", 52: "backpropagation explained",
    53: "neural network from scratch numpy", 54: "pytorch tensors autograd tutorial",
    55: "pytorch dataset dataloader nn.module", 56: "pytorch training loop tutorial",
    57: "pytorch fashion mnist classifier", 58: "convolutional neural network explained",
    59: "data augmentation dropout batch normalization", 60: "transfer learning pytorch resnet",
    61: "word embeddings word2vec explained", 62: "rnn lstm explained", 63: "attention mechanism explained",
    64: "learning rate scheduler early stopping mixed precision pytorch", 65: "mlflow experiment tracking tutorial",
    66: "pytorch image classification project", 67: "self attention multi head attention explained",
    68: "tokenization positional encoding bert vs gpt", 69: "hugging face transformers tutorial pipeline tokenizer",
    70: "how large language models work tokens sampling", 71: "claude api python tutorial anthropic",
    72: "llm structured output tool calling tutorial", 73: "prompt engineering few shot chain of thought",
    74: "prompt injection guardrails llm", 75: "llm evaluation llm as a judge",
    76: "rag vs fine tuning vs prompt engineering", 77: "instruction dataset for llm fine tuning",
    78: "qlora fine tuning peft tutorial", 79: "text embeddings semantic search explained",
    80: "build semantic search engine python embeddings", 81: "retrieval augmented generation explained",
    82: "rag chunking strategies", 83: "rag from scratch python", 84: "faiss chromadb vector database tutorial",
    85: "pgvector pinecone vector database", 86: "hybrid search reranking rag",
    87: "langchain tutorial for beginners", 88: "llamaindex tutorial", 89: "ragas rag evaluation",
    90: "react agent tool calling llm explained", 91: "langgraph tutorial",
    92: "model context protocol mcp explained", 93: "rag chatbot fastapi project",
    94: "rag citations guardrails evaluation", 95: "docker tutorial for machine learning",
    96: "docker compose fastapi tutorial", 97: "aws iam s3 ec2 tutorial for beginners",
    98: "deploy docker container on aws ec2", 99: "amazon bedrock tutorial python",
    100: "amazon bedrock knowledge base agents tutorial", 101: "sagemaker training job endpoint tutorial",
    102: "mlops ci cd github actions model registry", 103: "data drift model monitoring explained",
    104: "deploy rag application on aws", 105: "github portfolio readme data science projects",
    106: "ai engineer interview questions",
}
STOP = {"and", "the", "for", "with", "in", "on", "of", "to", "a", "vs", "how", "what", "is", "explained",
        "tutorial", "python", "intuition", "beginners", "from", "your", "vs"}


def query_for(t):
    q = QUERIES.get(t["id"])
    if q:
        return q
    words = re.sub(r"[^\w\s/+.-]", " ", t["topic"]).split()
    return " ".join(words[:8]) + " tutorial"


def search_url(t, lang="en"):
    q = query_for(t) + (" in hindi" if lang == "hi" else "")
    return "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)


# ---------------- YouTube search page ----------------
def _fetch(url):
    with _net_lock:                                   # at most one request every 4 s
        wait = _last_call[0] + 4 - time.time()
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9",
                                                   "Cookie": "CONSENT=YES+1"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        finally:
            _last_call[0] = time.time()


def _text(node):
    if not isinstance(node, dict):
        return ""
    if "simpleText" in node:
        return node["simpleText"]
    return "".join(r.get("text", "") for r in node.get("runs", []))


def _walk(o):
    if isinstance(o, dict):
        if "videoRenderer" in o:
            yield o["videoRenderer"]
        for v in o.values():
            yield from _walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk(v)


def _seconds(s):
    try:
        parts = [int(x) for x in (s or "").split(":")]
    except ValueError:
        return None
    n = 0
    for p in parts:
        n = n * 60 + p
    return n or None


def _views(s):
    digits = re.sub(r"[^\d]", "", (s or "").split(" ")[0])
    return int(digits) if digits else 0


def _age_years(s):
    m = re.search(r"(\d+)\s+(year|month|week|day|hour)", s or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n if unit == "year" else n / 12 if unit == "month" else 0


def search(query):
    """Videos from one YouTube search: [{video_id, title, channel, duration_sec, views, published}]."""
    html = _fetch("https://www.youtube.com/results?hl=en&gl=IN&search_query=" + urllib.parse.quote_plus(query))
    m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return []
    out, seen = [], set()
    for v in _walk(data):
        vid = v.get("videoId")
        if not vid or vid in seen or not re.fullmatch(r"[\w-]{11}", vid):
            continue
        seen.add(vid)
        dur = _seconds(_text(v.get("lengthText")))
        if not dur:                                   # live streams, premieres
            continue
        out.append({"video_id": vid, "title": _text(v.get("title"))[:255],
                    "channel": _text(v.get("ownerText") or v.get("longBylineText"))[:120],
                    "duration_sec": dur, "views": _views(_text(v.get("viewCountText"))),
                    "published": _text(v.get("publishedTimeText"))[:40]})
    return out


# ---------------- ranking ----------------
def is_hindi(v):
    t = v["title"]
    return bool(re.search(r"[\u0900-\u097F]", t)) or bool(re.search(r"\bhindi\b", t + " " + (v["channel"] or ""), re.I)) \
        or any(c in (v["channel"] or "").lower() for c in ("campusx", "chai aur code", "codewithharry", "apna college",
                                                          "gate smashers", "5 minutes engineering"))


def trusted(v):
    ch = (v.get("channel") or "").lower()
    return any(c in ch for c in TRUSTED)


def keywords(query):
    return {w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in STOP and len(w) > 1}


def relevance(v, query):
    """Share of the topic's keywords found in the title (0..1)."""
    words = keywords(query)
    if not words:
        return 1.0
    title = re.sub(r"[^a-z0-9]+", " ", v["title"].lower())
    found = sum(1 for w in words if re.search(r"\b" + re.escape(w), title))
    return min(1.0, found / min(len(words), 3))       # 3 key terms matched is enough


def score(v, query, phase_no):
    d = v["duration_sec"] / 60
    if d < 2.5:
        return -99                                    # Shorts and teasers
    rel = relevance(v, query)
    if rel < 0.34:
        return -99                                    # popular but about something else: better to show fewer
    s = 1.2 * math.log10(v["views"] + 10) + 4 * rel
    if trusted(v):
        s += 3
    elif v["views"] < 3000:
        s -= 2                                        # unproven
    s += 1.5 if 5 <= d <= 45 else 0 if d < 5 else 0.5 if d <= 90 else -1.5 if d <= 180 else -3
    age = _age_years(v.get("published"))
    if age is not None:
        if phase_no >= 5 and age > 2:                 # GenAI/RAG/agents change fast
            s -= 2
        elif phase_no == 7 and age > 3:               # cloud consoles change
            s -= 1.5
        elif age > 8:
            s -= 0.5
    if re.search(r"#shorts|\bshorts\b|reaction|podcast|live stream|news", v["title"].lower()):
        s -= 3
    return s


def pick(t, en_results, hi_results):
    q = query_for(t)
    pool = {}
    for v in en_results + hi_results:
        pool.setdefault(v["video_id"], v)
    ranked = sorted(pool.values(), key=lambda v: score(v, q, t["phase_no"]), reverse=True)
    en = [v for v in ranked if not is_hindi(v) and score(v, q, t["phase_no"]) >= MIN_SCORE][:KEEP_EN]
    hi = [v for v in ranked if is_hindi(v) and score(v, q, t["phase_no"]) >= MIN_SCORE][:KEEP_HI]
    for lang, lst in (("en", en), ("hi", hi)):
        for i, v in enumerate(lst):
            v.update(lang=lang, rank_no=i + 1, trusted=int(trusted(v)))
    return en + hi


# ---------------- per topic (cached) ----------------
def fetch_for_topic(t):
    """Search YouTube for this topic and save the picks. Returns the number saved."""
    q = query_for(t)
    try:
        en = search(q + " tutorial" if "tutorial" not in q else q)
        hi = search(q + " in hindi")
    except Exception:                                 # noqa: BLE001  (offline, blocked, changed page)
        _failed[t["id"]] = time.time()
        raise
    picks = pick(t, en, hi)
    if not picks:
        _failed[t["id"]] = time.time()
        return 0
    db.videos_save(t["id"], picks)
    _failed.pop(t["id"], None)
    return len(picks)


def for_topic(t, refresh=False):
    """Cached videos for a topic, fetching from YouTube when there are none yet (or refresh=True)."""
    rows = db.videos(t["id"])
    if refresh or not rows:
        if not refresh and time.time() - _failed.get(t["id"], 0) < 600:
            return rows, "YouTube search failed a few minutes ago; try again later."
        try:
            fetch_for_topic(t)
        except Exception as e:                        # noqa: BLE001
            return db.videos(t["id"]), f"Couldn't reach YouTube ({type(e).__name__})."
        rows = db.videos(t["id"])
    return rows, None


def prefetch_one():
    """Background: fill in the next topic that has no videos (current + upcoming first). True if it fetched."""
    cur = db.current_topic()
    order = db.q("SELECT p.* FROM study_plan p LEFT JOIN (SELECT topic_id, MAX(fetched_at) AS f FROM topic_videos "
                 "GROUP BY topic_id) v ON v.topic_id = p.id "
                 "WHERE v.f IS NULL OR (v.f < NOW() - INTERVAL %s DAY AND p.status <> 'completed') "
                 "ORDER BY (p.sort_order < %s), p.sort_order", (STALE_DAYS, cur["sort_order"] if cur else 0))
    for t in order:
        if time.time() - _failed.get(t["id"], 0) < 6 * 3600:
            continue
        try:
            fetch_for_topic(t)
        except Exception:                             # noqa: BLE001  offline or blocked: back off 10 min
            time.sleep(600)
        return True
    return False
