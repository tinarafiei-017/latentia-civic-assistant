# Latentia civic assistant (Workshop 8)

```
app/                     the assistant (FastAPI): GET /health, POST /documents, POST /chat
  main.py                entry point, cookie `latentia_sid`
  core/                  config.py (env settings), llm.py (OpenAI-compatible client), prompts.py (loader)
  prompts/               the text sent to the language model (answer, rerank, intent): edit here, see prompts/README.md
  ingestion/             extract.py, ocr.py, layout.py, tables.py, chunking.py   (PDF -> clean chunks)
  rag/                   store.py (BM25 + fusion), vectordb.py (Qdrant), qa.py (rerank, grounded answer, citations)
  agent/                 agent.py (state machine, write safety), cases.py (case service client)
  eval/                  retrieval eval, extraction audit, dev extract
  tests/                 test_lost_response.py (a write whose answer is lost is never retried)
dummy_case_service/      our own copy of the case service contract (dev/test only)
harness/                 7 versioned HTTP tests, rubric, mock assistant (see harness/README.md)
models/                  the 3 OCR ONNX models (mounted into the container)
docker-compose.yml       app + qdrant (+ dummy-cases with `--profile dev`)
.env.example             copy to .env (never committed)
PIPELINE.md              how every stage works and why
```

## Run the dummy case service alone

```bash
cd dummy_case_service
pip install -r requirements.txt pytest httpx
python -m pytest -q                       # 21 tests
API_TOKEN=dev-token uvicorn main:app --port 9000      # bash
# PowerShell:  $env:API_TOKEN="dev-token"; python -m uvicorn main:app --port 9000

curl -H 'Authorization: Bearer dev-token' localhost:9000/cases
```

Test-only helpers (not in the real contract):

| Call | Effect |
|---|---|
| `POST /_admin/reset` | restore seed data |
| `POST /_admin/unavailable?on=true` | contract endpoints return 503 (`&scope=writes` fails only writes) |
| `GET /_admin/state` | case references, follow-up IDs and `write_attempts` (detects automatic retries) |

Seed data: an inspection with no completed repair (`repair_pending`), a
completed case, and a case with a saved note. Discover references with
`GET /cases`; do not hardcode them in the assistant.

## Run everything

```bash
cp .env.example .env     # set PLATFORM=linux/amd64 on an x86 laptop
docker compose up --build
curl localhost:8080/health
```


## Run the app (development)

```
# terminal 1: dummy case service
cd dummy_case_service && API_TOKEN=dev-token python -m uvicorn main:app --port 9000
# terminal 2: the app (without LLM_MODEL it runs in OFFLINE DEV MODE)
cd app && CASE_SERVICE_URL=http://localhost:9000 CASE_SERVICE_TOKEN=dev-token DATA_DIR=./data python -m uvicorn main:app --port 8080
# upload the PDFs, then chat
curl -F "file=@some.pdf" localhost:8080/documents
```
(PowerShell: set variables with `$env:NAME="value"` first.) With a model: also set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_MODEL`, `EMBEDDING_API_KEY`.


## Release day on the Spark (self-service runbook: no answers needed from anyone)

We do not know in advance how the Spark is set up, so there are two delivery paths and the app
adapts to the rest.

**Path A: build on the Spark (needs internet for `pip` during the build)**
```
git clone <our repo> && cd <repo>
cp .env.example .env     # edit: CASE_SERVICE_URL/TOKEN, LLM_BASE_URL, EMBEDDING_BASE_URL; models can stay "auto"
docker compose up --build -d
curl localhost:8080/health
```

**Path B: no internet on the Spark: build the image beforehand, carry it over**
```
# on a laptop with Docker + buildx (QEMU emulation makes arm64 builds slow but they work)
docker buildx build --platform linux/arm64 -t latentia-app:release --load ./app
docker save latentia-app:release | gzip > latentia-app-arm64.tar.gz
# copy latentia-app-arm64.tar.gz, docker-compose.yml and .env to the Spark, then:
gunzip -c latentia-app-arm64.tar.gz | docker load
docker compose up -d     # no --build: it uses the loaded image
```

**Things the app works out by itself**
- Model names: `LLM_MODEL=auto` / `EMBEDDING_MODEL=auto` ask the vLLM server (`GET /v1/models`) which
  model it serves. If the Spark serves generation and embeddings on different ports, set the two
  `*_BASE_URL` separately.
- OCR: RapidOCR ships its own models inside the pip package, so OCR works offline. The workshop models in
  `models/` are an upgrade, used only if present and verified (`models/README.md`).
- Case service: only a URL and a token. Weights, keys and the index are never inside the image.

**Evidence run** (`harness/README.md`): run the harness against `http://<spark>:8080`.
TC07 (case service down) needs a way to break the case service. If the hosted service has no
`/_admin`, TC07 is skipped; to still show the behaviour, start a second copy of the app with
`CASE_SERVICE_URL=http://localhost:1` (nothing listens there) and send it a confirmed write: it must
answer "cannot verify", not "saved", and make no retry.
