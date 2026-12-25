from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    llm_base_url: str = Field(default="", alias="LLM_BASE_URL")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="Qwen/Qwen4-35B-A3B", alias="LLM_MODEL")

    max_upload_mb: int = Field(default=50, alias="MAX_UPLOAD_MB")
    max_query_rows: int = Field(default=5000, alias="MAX_QUERY_ROWS")
    max_sql_retries: int = Field(default=2, alias="MAX_SQL_RETRIES")

    data_dir: Path = Field(default=Path("data"), alias="DATA_DIR")
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    site_passcode: str = Field(default="", alias="SITE_PASSCODE")

    @property
    def duckdb_path(self) -> Path:
        return self.data_dir / "notableau.duckdb"

    @property
    def meta_db_path(self) -> Path:
        return self.data_dir / "metadata.db"

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url.strip() and self.llm_api_key.strip())

    @property
    def passcode_enabled(self) -> bool:
        return bool(self.site_passcode.strip())
