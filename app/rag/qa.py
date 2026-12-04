"""Grounded answers: retrieve, answer only from the retrieved pages, cite document_id + page."""
from __future__ import annotations

import json
import os
import re
import sys

from core import llm, prompts
from rag.store import Index, tokens

HEDGE = ("I cannot verify that from the loaded documents, so I won't guess. "
         "Please check with the relevant team or rephrase the question.")

SYSTEM = prompts.load("answer")


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if len(p.strip()) > 20]


CANDIDATES = 8


def rerank(hits, query: str, k: int = 5):
    """Second pass over the candidates. With an LLM: it scores each chunk 0-10 for the
    question. Offline: retrieval order, with very weak keyword matches pushed down."""
    if len(hits) <= 1:
        return hits
    if llm.llm_configured():
        try:
            listing = "\n\n".join(f"[{i}] {c.text[:700]}" for i, (c, _, _) in enumerate(hits, 1))
            out = llm.chat([{"role": "system", "content": prompts.load("rerank")},
                            {"role": "user", "content": f"QUESTION: {query}\n\n{listing}"}], json_mode=True)
            scores = json.loads(out)["scores"]
            if len(scores) == len(hits):
                order = sorted(range(len(hits)), key=lambda i: (-float(scores[i]), -hits[i][1]))
                return [hits[i] for i in order][:k]
        except (llm.ModelError, ValueError, KeyError, TypeError):
            pass                              # keep the retrieval order
    # offline: keep the BM25/vector order (it already weights rare terms), push very weak matches down
    return sorted(hits, key=lambda h: (h[2] < 0.2, -h[1]))[:k]


def retrieve(index: Index, query: str):
    return rerank(index.search(query, CANDIDATES), query)


def answer(index: Index, question: str, case_facts: str = "", query: str = "",
           min_cover: float = 0.6):
    """Returns (reply, citations[list[{document_id,page}]])."""
    hits = retrieve(index, query or question)
    if not hits:
        return HEDGE, []
    if llm.llm_configured():
        return _llm_answer(hits, question, case_facts)
    return _extractive(hits, question, min_cover)


_MARK = re.compile(r"\[\s*(\d+(?:\s*[,;]\s*\d+)*)\s*\]")   # [1] and also [1, 2]


def _used(text, hits):
    nums = {int(n) for grp in _MARK.findall(text) for n in re.findall(r"\d+", grp)}
    return sorted(n for n in nums if 1 <= n <= len(hits))


def _llm_answer(hits, question, case_facts):
    sources = "\n\n".join(f"[{i}] ({c.label})\n{c.text}"
                          for i, (c, _, _) in enumerate(hits, 1))
    user = (f"SOURCES:\n{sources}\n\n" + (f"CASE FACTS:\n{case_facts}\n\n" if case_facts else "")
            + f"QUESTION: {question}")
    try:
        text = llm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
        used = _used(text, hits)
        if not used and "cannot verify" not in text.lower():
            # the model answered without [n] markers: ask once more, stricter (read-only, safe to repeat)
            text = llm.chat([{"role": "system", "content": SYSTEM},
                             {"role": "user", "content": user + "\n\n" + prompts.load("answer_reminder")}])
    except llm.ModelError:
        return ("I cannot verify that right now: the language model is unavailable. "
                "Nothing was recorded."), []
    if os.getenv("DEBUG_QA"):
        print("QA-DEBUG sources:", [c.label for c, _, _ in hits], "| raw answer:", text[:600], file=sys.stderr, flush=True)
    used = _used(text, hits)
    if not used or "cannot verify" in text.lower():
        return (text if "cannot verify" in text.lower() else HEDGE), []
    cites, seen = [], set()
    for n in used:
        c = hits[n - 1][0]
        if (c.document_id, c.page) not in seen:
            seen.add((c.document_id, c.page))
            cites.append({"document_id": c.document_id, "page": c.page})
    return _clean(text), cites


def _clean(text: str) -> str:
    """Remove [n] markers and any internal prompt labels the model may echo (e.g. [CASE FACTS])."""
    text = re.sub(r"\s*" + _MARK.pattern, "", text)
    text = re.sub(r"\s*\[(?:CASE FACTS|SOURCES?)\]", "", text, flags=re.I)
    text = re.sub(r"\s*\*\*\s*\*\*", "", text)
    return text.strip()


def _extractive(hits, question, min_cover=0.6):
    """OFFLINE DEV MODE: quote the most relevant sentences of the best page."""
    chunk, _, cover = hits[0]
    if cover < min_cover:                       # most question terms are not in the best chunk
        return HEDGE, []
    q = set(tokens(question))
    sents = _sentences(chunk.text)
    ranked = sorted(range(len(sents)), key=lambda i: -len(q & set(tokens(sents[i]))))[:3]
    picked = [sents[i] for i in sorted(ranked) if q & set(tokens(sents[i]))]
    if not picked:
        return HEDGE, []
    return (f"According to {chunk.filename.rsplit('.', 1)[0]} (page {chunk.page}): "
            + " ".join(picked), [{"document_id": chunk.document_id, "page": chunk.page}])
