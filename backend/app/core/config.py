from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PBI_", env_file=".env", extra="ignore")

    env: str = "production"
    secret_key: str
    data_dir: Path = Path("/data")

    db_host: str = "appdb"
    db_port: int = 5432
    db_user: str = "privatebi"
    db_password: str = "privatebi"
    db_name: str = "privatebi"

    cookie_secure: bool = False
    session_ttl_minutes: int = 480

    @field_validator("secret_key")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError("PBI_SECRET_KEY должен быть не короче 32 символов (openssl rand -hex 32)")
        return v

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


def get_test_database_url() -> str:
    s = get_settings()
    return (
        f"postgresql+psycopg://{s.db_user}:{s.db_password}"
        f"@{s.db_host}:{s.db_port}/{s.db_name}_test"
    )
