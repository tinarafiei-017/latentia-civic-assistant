"""Layer-by-layer retrieval evaluation (run inside the container, after the PDFs were uploaded):
    docker compose exec app python -m eval.eval_retrieval
Modes: keyword (BM25), vector, hybrid (RRF), hybrid+rerank (what /chat uses).
Metric: hit@1/3/5 = a gold (document, page) is among the first k results."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from core import llm
from rag import qa
from rag.store import Index

K = (1, 3, 5)
here = Path(__file__).parent
questions = json.loads((here / "eval_questions.json").read_text(encoding="utf-8"))["questions"]
index = Index()
print(f"index: {len(index.docs)} documents, {len(index.chunks)} chunks, vectors: {index.vdb.count()}")
if not index.chunks:
    sys.exit("index is empty: upload the PDFs through POST /documents first")
by_id = {c.chunk_id: c for c in index.chunks}


def keyword(q):
    orig = llm.embeddings_configured
    llm.embeddings_configured = lambda: False
    try:
        return [h[0] for h in index.search(q, 5)]
    finally:
        llm.embeddings_configured = orig


def vector(q):
    return [by_id[i] for i in index.vdb.search(llm.embed_query(q), 5) if i in by_id]


def hybrid(q):
    return [h[0] for h in index.search(q, 5)]


def hybrid_rerank(q):
    return [h[0] for h in qa.retrieve(index, q)]


MODES = {"keyword": keyword, "vector": vector, "hybrid": hybrid, "hybrid+rerank": hybrid_rerank}
if not llm.embeddings_configured():
    MODES.pop("vector")
    MODES.pop("hybrid")
    print("WARNING: no embedding model configured: only keyword and rerank-on-keyword can run")


def rank_of(chunks, gold):
    for r, c in enumerate(chunks, 1):
        for g in gold:
            if g["doc"].lower() in c.filename.lower() and c.page in g["pages"]:
                return r
    return None


results = {m: [] for m in MODES}
rows = []
for q in questions:
    row = {"id": q["id"], "q": q["q"]}
    for m, fn in MODES.items():
        try:
            r = rank_of(fn(q["q"]), q["gold"])
        except Exception as exc:                       # keep going, show the error
            print(f"{q['id']} {m}: ERROR {exc}")
            r = None
        results[m].append(r)
        row[m] = r
    rows.append(row)

print("\nrank of the first correct page (- = not in top 5)\n")
print(f"{'id':5}" + "".join(f"{m:>15}" for m in MODES) + "  question")
for row in rows:
    print(f"{row['id']:5}" + "".join(f"{(row[m] or '-'):>15}" for m in MODES) + "  " + row["q"][:55])

n = len(questions)
summary = {}
print("\nsummary (share of questions)\n")
print(f"{'mode':15}" + "".join(f"{'hit@'+str(k):>9}" for k in K) + f"{'MRR':>9}")
for m, ranks in results.items():
    hits = {k: sum(1 for r in ranks if r and r <= k) / n for k in K}
    mrr = sum(1 / r for r in ranks if r) / n
    summary[m] = {**{f"hit@{k}": round(v, 3) for k, v in hits.items()}, "MRR": round(mrr, 3)}
    print(f"{m:15}" + "".join(f"{hits[k]:9.2f}" for k in K) + f"{mrr:9.2f}")

out = here / "data" / "eval_retrieval.json" if (here / "data").exists() else Path("/data/eval_retrieval.json")
try:
    out.write_text(json.dumps({"time": time.strftime("%F %T"), "n": n, "summary": summary, "rows": rows},
                              indent=1), encoding="utf-8")
    print(f"\nsaved {out}")
except OSError:
    pass
