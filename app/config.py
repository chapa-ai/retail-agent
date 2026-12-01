from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    gemini_api_key: str
    gcp_project_id: str = "bigquery-public-data"
    user_id: str = "default"
    chroma_persist_dir: str = "data/chroma"
    sqlite_db_path: str = "data/retail_agent.db"
    log_dir: str = "logs"
    rag_similarity_threshold: float = 0.90
    sql_max_retries: int = 2
    sql_default_limit: int = 1000
    gemini_model: str = "gemini-3.8-flash"
    embedding_model: str = "models/text-embedding-004"
    bq_maximum_bytes_billed: int = 1_000_000_000  # 1 GB hard cap per query
    rate_limit_base_sleep: float = 1.0
    rate_limit_max_sleep: float = 60.0
    rate_limit_jitter_pct: float = 0.20

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )


settings = Settings()
