"""Vector database: Qdrant.

  QDRANT_URL set    -> a Qdrant server (docker compose service `qdrant`, http://qdrant:6333)
  QDRANT_URL empty  -> Qdrant in local-file mode under DATA_DIR/qdrant (same API, no server;
                       used for development and tests)

One collection, cosine distance. One point per chunk; the payload carries the chunk's
metadata (document_id, page, title, section, method, has_table, needs_review) so searches
can be filtered later. The chunk text itself stays in index.json (the keyword index reads it).
If the embedding size changes (another embedding model), the collection is recreated:
vectors of other sizes cannot be compared.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from qdrant_client import QdrantClient, models

from core.config import settings

COLLECTION = "chunks"
_NS = uuid.UUID("6f1c1e0e-5a58-4d0a-9d55-3a6c1c1c2b11")


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_NS, chunk_id))        # stable: re-ingesting a chunk overwrites its point


class VectorDB:
    def __init__(self, data_dir: Path):
        if settings.qdrant_url:
            self.client = QdrantClient(url=settings.qdrant_url, timeout=30)
            self.mode = f"server {settings.qdrant_url}"
        else:
            path = data_dir / "qdrant"
            path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(path))
            self.mode = f"local file {path}"

    # -------------------------------------------------------------- helpers
    def _dim(self) -> int | None:
        if not self.client.collection_exists(COLLECTION):
            return None
        return self.client.get_collection(COLLECTION).config.params.vectors.size

    def _ensure(self, dim: int) -> None:
        current = self._dim()
        if current == dim:
            return
        if current is not None:                      # another embedding model: start over
            self.client.delete_collection(COLLECTION)
        self.client.create_collection(
            COLLECTION, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE))
        self.client.create_payload_index(COLLECTION, "document_id", models.PayloadSchemaType.KEYWORD)

    # ------------------------------------------------------------------ API
    def replace_document(self, document_id: str, chunks, vectors) -> None:
        """Remove the document's old points, then add the new ones."""
        if len(vectors):
            self._ensure(len(vectors[0]))
        elif self._dim() is None:
            return
        self.delete_document(document_id)
        if not len(vectors):
            return
        self.client.upsert(COLLECTION, points=[
            models.PointStruct(
                id=point_id(c.chunk_id), vector=[float(x) for x in v],
                payload={"chunk_id": c.chunk_id, "document_id": c.document_id, "page": c.page,
                         "title": c.title, "section": c.section, "method": c.method,
                         "has_table": c.has_table, "needs_review": c.needs_review})
            for c, v in zip(chunks, vectors)], wait=True)

    def delete_document(self, document_id: str) -> None:
        if self._dim() is None:
            return
        self.client.delete(COLLECTION, points_selector=models.FilterSelector(
            filter=models.Filter(must=[models.FieldCondition(
                key="document_id", match=models.MatchValue(value=document_id))])), wait=True)

    def search(self, vector, limit: int = 20, document_id: str | None = None) -> list[str]:
        """chunk_ids, best first."""
        dim = self._dim()
        if dim is None or dim != len(vector):
            return []
        flt = (models.Filter(must=[models.FieldCondition(
            key="document_id", match=models.MatchValue(value=document_id))]) if document_id else None)
        res = self.client.query_points(COLLECTION, query=[float(x) for x in vector], limit=limit,
                                       query_filter=flt, with_payload=["chunk_id"])
        return [p.payload["chunk_id"] for p in res.points]

    def count(self) -> int:
        return self.client.count(COLLECTION).count if self._dim() is not None else 0
