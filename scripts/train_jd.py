"""Train jd_weights.json (which sentences of a job post carry information) from the owner's own history. Free, offline, ~1-2 min.

python -m scripts.train_jd [--check]     # --check = only measure the current weights on the held-out posts

Labels, no hand-written word list: positive = sentences the AI quoted as its evidence; weak negative = sentences repeated word for word in 3+
DIFFERENT roles of the same company (boilerplate), minus any the AI ever quoted. Posts are split by company: 20% are never trained on.
Only words seen in 25+ posts of 10+ companies are stored (no names, no addresses).
"""
from __future__ import annotations

import collections
import glob
import gzip
import hashlib
import json
import re
import sys

from fresherpilot.core import users

users.local_token()
from fresherpilot.jobs import jd  # noqa: E402
from fresherpilot.jobs import llm_filter as L  # noqa: E402


def norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def load() -> list[dict]:
    from fresherpilot.server import _normalize_job

    raw = json.loads(users.path("jobs_cache.json").read_text(encoding="utf-8"))
    raw = raw if isinstance(raw, list) else raw.get("jobs", raw)
    raw = list(raw.values()) if isinstance(raw, dict) else raw
    verd = dict(L._load_cache())
    adir = users.path("archive")
    for f in glob.glob(str(adir / "verdicts_*.json.gz")):
        try:
            for k, v in json.load(gzip.open(f, "rt", encoding="utf-8")).items():
                verd.setdefault(k, v)
        except (OSError, ValueError):
            pass
    out, seen = [], set()

    def rows():
        yield from (x for x in raw if isinstance(x, dict))
        for f in glob.glob(str(adir / "jobs_*.jsonl.gz")):
            for line in gzip.open(f, "rt", encoding="utf-8"):
                try:
                    yield json.loads(line)
                except ValueError:
                    pass

    for x in rows():
        try:
            j = _normalize_job(x)
        except Exception:  # noqa: BLE001
            continue
        d = j.get("description") or ""
        h = hashlib.md5(norm(d)[:3000].encode()).hexdigest()
        if len(d) < 600 or h in seen:
            continue
        seen.add(h)
        v = verd.get(L.job_key(j)) or {}
        out.append({"company": norm(str(j.get("company") or j.get("employer") or "?")), "title": norm(str(j.get("title") or "")), "text": d,
                    "ev": str(v.get("experience_evidence") or ""), "job": j, "v": v})
    return out


def held(company: str) -> bool:
    return int(hashlib.md5(company.encode()).hexdigest(), 16) % 5 == 0


def evidence_hit(seg: str, ev: str) -> bool:
    a, b = norm(seg), norm(ev)
    return len(b) >= 8 and (b in a or (len(a) >= 25 and a in b))


def train(posts: list[dict]) -> None:
    import numpy as np
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression

    rep: dict = collections.defaultdict(set)
    df, dc = collections.Counter(), collections.defaultdict(set)
    data = []
    for p in posts:
        if held(p["company"]):
            continue
        segs = jd.segments(p["text"])
        words = set()
        for s in segs:
            rep[(p["company"], norm(s))].add(p["title"])
            words |= jd.tokens(s)
            data.append((p, s))
        df.update(words)
        for w in words:
            dc[w].add(p["company"])
    vocab = {w for w, n in df.items() if n >= 25 and len(dc[w]) >= 10}
    quoted = {(p["company"], norm(s)) for p, s in data if p["ev"] and evidence_hit(s, p["ev"])}
    X, y, w = [], [], []
    for p, s in data:
        key = (p["company"], norm(s))
        if key in quoted:
            lab, wt = 1, 1.0
        elif len(s) > 25 and len(rep[key]) >= 3 and not jd.has_contact(s):
            lab, wt = 0, 1.0
        else:
            continue
        X.append({t: 1 for t in jd.tokens(s) if t in vocab})
        y.append(lab)
        w.append(wt)
    print("training sentences", len(y), "positive", sum(y))
    vec = DictVectorizer()
    M = vec.fit_transform(X)
    M = M.multiply(1 / np.sqrt(np.maximum(1, M.getnnz(axis=1)))[:, None]).tocsr()
    clf = LogisticRegression(C=2.0, max_iter=400, class_weight="balanced").fit(M, y, sample_weight=w)
    co = {t: round(float(c), 3) for t, c in zip(vec.get_feature_names_out(), clf.coef_[0]) if abs(c) >= 0.25}
    model = {"b": round(float(clf.intercept_[0]), 4), "w": co, "boiler": []}
    jd._W.clear()
    jd._W.update(model)
    # proven boilerplate: word for word in 4+ different roles of one company, never quoted as evidence, no digit in it (years, batches, pay) and no contact
    q = {jd.fingerprint(s) for p, s in data if (p["company"], norm(s)) in quoted}
    cnt = collections.Counter(p["company"] + "|" + norm(s) for p, s in data)
    evs = sorted(jd.score(s) for p, s in data if (p["company"], norm(s)) in quoted)
    floor = evs[int(len(evs) * 0.01)]   # a repeated sentence that looks at all like a rule about the candidate is never boilerplate
    low = {norm(s) for p, s in data if jd.score(s) < floor}
    bo: dict = {}
    for (c, t), titles in rep.items():
        if len(titles) >= 4 and t in low and len(t) > 45 and not re.search(r"[0-9]", t):
            bo[jd.fingerprint(t)] = cnt[c + "|" + t]
    model["boiler"] = sorted(sorted((k for k in bo if k not in q), key=lambda k: -bo[k])[:6000])
    jd.WEIGHTS.write_text(json.dumps(model, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    jd._W.clear()
    print("words", len(co), "boilerplate sentences", len(model["boiler"]), "file KB", jd.WEIGHTS.stat().st_size // 1024)


def measure(posts: list[dict]) -> None:
    test = [p for p in posts if held(p["company"]) and len(jd.clean(p["text"])) > 1800]
    print("held-out posts", len(test))
    has = lambda t, ev: norm(ev) in norm(t)  # noqa: E731
    ev = [p for p in test if p["ev"] and len(norm(p["ev"])) >= 8 and has(p["text"], p["ev"])]
    print("with an evidence quote", len(ev))
    print("avg chars: full", round(sum(len(p["text"]) for p in test) / len(test)))
    for lim in (1400, 1600, 1800, 2000, 2400):
        r = [(p, *jd.split(p["text"], lim)) for p in test]
        con = [(p, a, b) for p, a, b in r if any(jd.contacts(p["text"])[k] for k in ("emails", "phones"))]
        lost = sum(any(norm(c) not in norm(a + " " + b) for c in jd.contacts(p["text"])["emails"]) for p, a, b in con)
        print(lim, "first", round(sum(len(a) for _, a, _ in r) / len(r)), "rest", round(sum(len(b) for _, _, b in r) / len(r)),
              "| evidence in first", sum(has(jd.split(p["text"], lim)[0], p["ev"]) for p in ev),
              "in first+rest", sum(has(" ".join(jd.split(p["text"], lim)), p["ev"]) for p in ev), f"| e-mail lost {lost}/{len(con)}")


if __name__ == "__main__":
    ps = load()
    print("posts", len(ps), "with evidence", sum(bool(p["ev"]) for p in ps))
    if "--check" not in sys.argv:
        train(ps)
    measure(ps)
