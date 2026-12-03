"""All configuration comes from environment variables (nothing baked into the image)."""
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Case service (dummy in development, hosted service on release day)
    case_service_url: str = "http://dummy-cases:9000"
    case_service_token: str = ""
    case_timeout_s: float = 10.0

    # OpenAI-compatible endpoints: OpenRouter in development, vLLM on the Spark.
    # Empty model name = "not configured": the app then runs in OFFLINE DEV MODE
    # (keyword search + extractive answers + rule-based intents). Never for release.
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_s: float = 60.0
    embedding_base_url: str = "https://openrouter.ai/api/v1"
    embedding_api_key: str = ""
    embedding_model: str = ""
    # Text put in front of every SEARCH QUERY (not documents). qwen3-embedding wants an instruction,
    # bge-m3 wants nothing. Example: "Instruct: Given a question, retrieve passages that answer it\nQuery: "
    embedding_query_prefix: str = ""

    # Qdrant server (docker compose service). Empty = local-file mode under DATA_DIR/qdrant.
    qdrant_url: str = ""

    data_dir: str = "/data"          # index lives here; starts empty
    ocr_model_dir: str = ""          # folder with the workshop RapidOCR models (see ocr.py)

    top_k: int = 5


settings = Settings()
