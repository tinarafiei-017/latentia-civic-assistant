"""Index: chunks + BM25 keyword search (index.json in DATA_DIR) + vectors in Qdrant (vectordb.py).

Starts empty (no prebuilt index). Search = keyword (BM25) and, when an embedding
model is configured, vector similarity, merged with reciprocal-rank fusion."""
from __future__ import annotations

import json
import math
import re
import threading
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np

from rag.vectordb import VectorDB
from ingestion.chunking import Chunk
from core.config import settings
from core import llm

STOP = set("""a an the and or of to in on at for from by with is are was were be been it its this that these
those as do does did can could should would will what which who whom whose how when where why i we you they he she
there their them our your my me not no if than then so such about into over under up out any some""".split())


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):       # tiny stemmer: repair/repairs/repaired
            if len(w) > len(suf) + 2 and w.endswith(suf):
                w = w[: -len(suf)]
                break
        out.append(w)
    return out


class Index:
    def __init__(self, data_dir: str | None = None):
        self.dir = Path(data_dir or settings.data_dir)
        self.lock = threading.RLock()
        self.chunks: list[Chunk] = []
        self.vdb = VectorDB(self.dir)
        self.docs: dict[str, dict] = {}
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        meta = self.dir / "index.json"
        if not meta.exists():
            return
        data = json.loads(meta.read_text(encoding="utf-8"))
        self.chunks = [Chunk(**c) for c in data["chunks"]]
        self.docs = data["docs"]

    def _save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "index.json").write_text(json.dumps(
            {"chunks": [asdict(c) for c in self.chunks], "docs": self.docs}), encoding="utf-8")

    # ---------------------------------------------------------------- ingest
    def add_document(self, document_id: str, info: dict, chunks: list[Chunk]) -> None:
        """Embed first (may raise ModelError), then store: vectors in Qdrant, chunks in index.json."""
        vecs = None
        if llm.embeddings_configured() and chunks:
            vecs = llm.embed([c.embed_text for c in chunks])
        with self.lock:
            if vecs is not None:
                self.vdb.replace_document(document_id, chunks, vecs)
            else:
                self.vdb.delete_document(document_id)
            self.chunks = [c for c in self.chunks if c.document_id != document_id] + chunks
            self.docs[document_id] = info
            self._save()

    # ---------------------------------------------------------------- search
    def search(self, query: str, k: int | None = None) -> list[tuple[Chunk, float, float]]:
        """Returns [(chunk, fused_score, keyword_coverage)] best first.
        keyword_coverage = share of query terms present in the chunk (0..1)."""
        k = k or settings.top_k
        with self.lock:
            chunks = list(self.chunks)
        if not chunks:
            return []
        q = tokens(query)
        if not q:
            return []
        docs_tok = [Counter(tokens(c.text)) for c in chunks]
        n = len(chunks)
        avg = sum(sum(d.values()) for d in docs_tok) / n or 1.0
        df = Counter(t for d in docs_tok for t in d)
        bm25 = np.zeros(n)
        for i, d in enumerate(docs_tok):
            dl = sum(d.values())
            for t in set(q):
                if t in d:
                    idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                    f = d[t]
                    bm25[i] += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / avg))
        cover = np.array([sum(t in d for t in set(q)) / len(set(q)) for d in docs_tok])
        fused = {i: 1 / (60 + r) for r, i in enumerate(np.argsort(-bm25)[:20]) if bm25[i] > 0}
        if llm.embeddings_configured():
            try:
                by_id = {c.chunk_id: i for i, c in enumerate(chunks)}
                for r, cid in enumerate(self.vdb.search(llm.embed_query(query), 20)):
                    if cid in by_id:
                        fused[by_id[cid]] = fused.get(by_id[cid], 0) + 1 / (60 + r)
            except Exception:
                pass                      # keyword search still works (embedding or Qdrant down)
        order = sorted(fused, key=fused.get, reverse=True)[:k]
        return [(chunks[i], fused[i], float(cover[i])) for i in order]
