"""Latentia civic assistant: HTTP API (contract: /health, /documents, /chat)."""
from __future__ import annotations

import hashlib
import logging
import os
import threading

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel

from core import llm, prompts
from agent.agent import Agent
from ingestion.chunking import build_chunks
from core.config import settings
from ingestion.extract import extract_pdf, pdf_title
from ingestion.ocr import OcrEngine
from rag.store import Index

log = logging.getLogger("latentia")
prompts.load_all()                   # a missing prompt file stops the app here, at start-up
app = FastAPI(title="Latentia civic assistant")
index = Index()
agent = Agent(index)
_ocr: OcrEngine | None = None
_ocr_lock = threading.Lock()
_ingest_lock = threading.Lock()      # one PDF at a time: OCR is CPU heavy
COOKIE = "latentia_sid"


def _engine() -> OcrEngine:
    global _ocr
    with _ocr_lock:
        if _ocr is None:
            _ocr = OcrEngine(settings.ocr_model_dir or os.environ.get("OCR_MODEL_DIR"))
        return _ocr


class ChatIn(BaseModel):
    message: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/documents", status_code=201)
def upload_document(file: UploadFile) -> dict[str, str]:
    """Synchronous: returns 201 only when the document is searchable."""
    data = file.file.read()
    if not data:
        raise HTTPException(400, "empty file")
    document_id = "doc_" + hashlib.sha256(data).hexdigest()[:16]
    try:
        with _ingest_lock:
            pages = extract_pdf(data, _engine())
    except Exception as exc:
        log.exception("extraction failed")
        raise HTTPException(422, f"could not read this PDF: {exc}") from exc
    name = file.filename or document_id
    chunks = build_chunks(document_id, name, pages, pdf_title(data))
    if not chunks:
        raise HTTPException(422, "no text could be extracted from this PDF")
    try:
        index.add_document(document_id, {"filename": name, "pages": len(pages),
                                         "chunks": len(chunks)}, chunks)
    except llm.ModelError as exc:
        raise HTTPException(503, f"embedding service unavailable: {exc}") from exc
    return {"document_id": document_id, "status": "ready"}


@app.post("/chat")
def chat(payload: ChatIn, request: Request, response: Response) -> dict:
    sid, out = agent.handle(request.cookies.get(COOKIE), payload.message)
    response.set_cookie(COOKIE, sid, httponly=True, samesite="lax")
    return out
