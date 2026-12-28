"""Bounded, exact page search over a fiscal-year slice of public filings."""
import math
import re
import unicodedata
from collections import Counter
from datetime import date
from functools import lru_cache

from sqlalchemy import text

# Canonical concept coordinates are independent of issuer, page and benchmark year.
CONCEPTS = {
    "归母净利润": ("归母净利润", "归属于上市公司股东的净利润", "归属于母公司股东的净利润"),
    "营业收入": ("营业收入", "营业总收入", "营收"),
    "每股收益": ("每股收益", "eps"),
    "净资产收益率": ("净资产收益率", "roe"),
    "经营现金流": ("经营活动产生的现金流量净额", "经营现金流", "经营性现金流"),
    "研发投入": ("研发投入", "研发费用", "研究开发支出"),
    "分红": ("现金分红", "利润分配", "派发现金红利"),
    "审计": ("审计意见", "审计报告", "会计师事务所"),
    "负债": ("负债", "债务"),
}
MODES = ("fulltext", "vector", "hybrid", "rerank", "table")


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).lower())


def features(value):
    terms = Counter()
    for word in re.findall(r"[一-鿿]+|[a-z]+|[0-9]{4}", value):
        if "一" <= word[0] <= "鿿":
            terms.update(word[i:i+2] for i in range(len(word)-1))
        else:
            terms[word] += 1
    concepts = {key for key, names in CONCEPTS.items() if any(n in value for n in names)}
    # Sparse normalized vectors over literal bigrams and financial concepts.
    vector = {key: 1 + math.log(n) for key, n in terms.items()}
    vector.update({"@" + c: 5.0 for c in concepts})
    norm = math.sqrt(sum(v*v for v in vector.values())) or 1
    return terms, concepts, {k: v/norm for k, v in vector.items()}


@lru_cache(maxsize=1024)
def page_features(body):
    return features(compact(body))


@lru_cache(maxsize=1024)
def table_features(body):
    # A numeric row may fall between two text fragments of a single PDF label.
    labels = compact(re.sub(r"(?m)^[ \t0-9.,%()+−-]+$", "", body))
    concepts = {k for k, aliases in CONCEPTS.items() if any(a in labels for a in aliases)}
    years = set(re.findall(r"(?:19|20)[0-9]{2}年", labels))
    return concepts, len(years) >= 3


def excerpt(body, terms, concepts):
    lines = body.splitlines()
    def score(line):
        value = compact(line)
        return sum(t in value for t in terms) + 8 * sum(
            any(n in value for n in CONCEPTS[c]) for c in concepts)
    best = max(range(len(lines)), key=lambda i: score(lines[i]))
    return "\n".join(lines[max(0, best-2):best+8])[:1000]


def search(engine, codes, report_year, query, *, as_of=None, mode="table", limit=5):
    """Filter on disclosure before selecting revisions. None is explicit archive mode."""
    if (not 1 <= len(codes) <= 4 or not all(re.fullmatch("[0-9]{6}", c) for c in codes)
            or not 1 <= limit <= 10 or mode not in MODES or not 1 <= len(query) <= 240):
        raise ValueError("Invalid search scope")
    if as_of is not None and not isinstance(as_of, date):
        raise ValueError("Expected a disclosure cutoff date")
    terms, concepts, vector = features(compact(query))
    if not vector:
        return []
    with engine.connect() as db:
        pages = db.execute(text("""
            WITH selected AS (
                SELECT DISTINCT ON (code,kind) id,code,kind,report_year,revision,disclosed_on,source_url,sha256
                FROM filings WHERE code=ANY(:codes) AND report_year=:year
                AND (CAST(:cutoff AS date) IS NULL OR disclosed_on<=:cutoff)
                ORDER BY code,kind,revision DESC
            )
            SELECT f.*,p.page,p.body FROM selected f JOIN filing_pages p ON p.filing_id=f.id
            WHERE length(trim(p.body))>0 ORDER BY code,kind,page LIMIT 1001
        """), dict(codes=list(codes), year=report_year, cutoff=as_of)).all()
    if len(pages) > 1000:
        raise ValueError("Search scope too large. Select fewer issuers.")
    if not pages:
        return []
    docs = [page_features(p.body) for p in pages]
    lengths = [sum(t.values()) for t, _, _ in docs]
    mean = sum(lengths) / len(docs) or 1
    idf = {t: math.log((len(pages)+1) / (.5+sum(t in d[0] for d in docs))) for t in terms}
    lexical, cosine = {}, {}
    for i, (tf, _, vec) in enumerate(docs):
        lexical[i] = sum(idf[t] * tf[t] * 2.2 / (tf[t]+1.2*(.25+.75*lengths[i]/mean)) for t in terms)
        cosine[i] = sum(v * vec.get(t, 0) for t, v in vector.items())

    def top(scores):
        return sorted((i for i, s in scores.items() if s > 0), key=lambda i: (-scores[i], i))

    if mode in ("fulltext", "vector"):
        scores = lexical if mode == "fulltext" else cosine
    else:
        scores = Counter()
        for channel in (lexical, cosine):
            for rank, i in enumerate(top(channel)[:30], 1):
                scores[i] += 1 / (60 + rank)
        if mode in ("rerank", "table"):
            years = set(re.findall(r"(?:19|20)[0-9]{2}", query))
            for i in scores:
                body = compact(pages[i].body)
                matched = docs[i][1]
                if mode == "table" and concepts:
                    labels, comparative = table_features(pages[i].body)
                    matched = matched | labels
                    if comparative and concepts & matched:
                        scores[i] += .005 * min(len(matched), 5)
                coverage = len(concepts & matched) / max(1, len(concepts))
                period = sum(y in body for y in years) / max(1, len(years))
                scores[i] += .04*coverage + .015*period + .01*cosine[i]
    order = top(scores)
    # In multi-issuer comparisons reserve the first round for distinct issuers.
    if len(codes) > 1:
        first = {}
        for i in order:
            first.setdefault(pages[i].code, i)
        order = list(first.values()) + [i for i in order if i not in first.values()]
    hits = []
    for i in order[:limit]:
        p = pages[i]
        hits.append(dict(code=p.code, report_year=p.report_year, kind=p.kind, revision=p.revision,
                         sha256=p.sha256, disclosed_on=p.disclosed_on, page=p.page,
                         citation=f"{p.source_url}#page={p.page}", score=round(scores[i], 8),
                         excerpt=excerpt(p.body, terms, concepts)))
    return hits
