import os
from unittest.mock import patch

import pytest
from pydantic import ValidationError


def make_settings(env_overrides: dict):
    """Create Settings with controlled env, isolated from real .env file."""
    with patch.dict(os.environ, env_overrides, clear=True):
        # Re-import to pick up patched env
        import importlib
        import app.config as config_module
        importlib.reload(config_module)
        from app.config import Settings
        # Pass a nonexistent env_file so pydantic-settings cannot read the real
        # .env from disk — only the patched os.environ is used.
        return Settings(_env_file="/nonexistent/.env")


def test_settings_defaults_with_api_key():
    """All optional fields resolve to documented defaults."""
    settings = make_settings({"GEMINI_API_KEY": "test-key"})
    assert settings.gemini_api_key == "test-key"
    assert settings.gcp_project_id == "bigquery-public-data"
    assert settings.user_id == "default"
    assert settings.chroma_persist_dir == "data/chroma"
    assert settings.sqlite_db_path == "data/retail_agent.db"
    assert settings.log_dir == "logs"
    assert settings.rag_similarity_threshold == 0.90
    assert settings.sql_max_retries == 2
    assert settings.sql_default_limit == 1000
    assert settings.gemini_model == "gemini-3.8-flash"
    assert settings.embedding_model == "models/text-embedding-004"
    assert settings.rate_limit_base_sleep == 1.0
    assert settings.rate_limit_max_sleep == 60.0
    assert settings.rate_limit_jitter_pct == 0.20


def test_settings_requires_gemini_api_key():
    """ValidationError raised when GEMINI_API_KEY is absent."""
    with patch.dict(os.environ, {}, clear=True):
        import importlib
        import app.config as config_module
        with pytest.raises((ValidationError, Exception)):
            # reload triggers Settings() at module level — if no GEMINI_API_KEY
            # in env or .env, that raises immediately.
            importlib.reload(config_module)
            from app.config import Settings
            Settings(_env_file="/nonexistent/.env")


def test_env_example_covers_all_settings_fields():
    """Every Settings field (except gemini_api_key which is required) has an entry in .env.example."""
    import pathlib
    env_example = pathlib.Path(".env.example").read_text()
    # Strip comment lines and blank lines
    keys_in_file = {
        line.split("=")[0].strip().upper()
        for line in env_example.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    from app.config import Settings
    settings_fields = {f.upper() for f in Settings.model_fields}
    missing = settings_fields - keys_in_file
    assert not missing, f"Settings fields missing from .env.example: {missing}"
