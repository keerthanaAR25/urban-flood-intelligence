"""Environment-based configuration. Secrets come only from environment / .env, never from code."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    run_mode: Literal["sample", "full"] = "full"
    data_root: Path = Field(default=PROJECT_ROOT / "data")
    results_root: Path = Field(default=PROJECT_ROOT / "results")
    log_level: str = "INFO"

    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_db: str = "flood_intel"
    pg_user: str = "flood"
    pg_password: SecretStr = SecretStr("")

    mongo_uri: SecretStr = SecretStr("mongodb://localhost:27017")
    mongo_db: str = "flood_events"

    influx_url: str = "http://localhost:8086"
    influx_org: str = "flood-research"
    influx_bucket: str = "usgs_water"
    influx_token: SecretStr = SecretStr("")
    influx_retention_days: int = 0

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr("")

    api_base_url: str = "http://localhost:8000"
    enable_external_apis: bool = False

    def resolved_data_root(self) -> Path:
        p = Path(self.data_root).expanduser()
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    def resolved_results_root(self) -> Path:
        p = Path(self.results_root).expanduser()
        p = p if p.is_absolute() else (PROJECT_ROOT / p).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    def pg_conninfo(self) -> str:
        return (f"host={self.pg_host} port={self.pg_port} dbname={self.pg_db} "
                f"user={self.pg_user} password={self.pg_password.get_secret_value()}")

    def public_summary(self) -> dict[str, Any]:
        """Configuration safe to display (no secrets)."""
        return {
            "run_mode": self.run_mode,
            "data_root": str(self.resolved_data_root()),
            "data_root_exists": self.resolved_data_root().exists(),
            "results_root": str(self.resolved_results_root()),
            "postgres": f"{self.pg_host}:{self.pg_port}/{self.pg_db} (user={self.pg_user})",
            "mongodb_db": self.mongo_db,
            "influxdb": f"{self.influx_url} org={self.influx_org} bucket={self.influx_bucket}",
            "neo4j": self.neo4j_uri,
            "secrets_configured": {
                "pg_password": bool(self.pg_password.get_secret_value()),
                "influx_token": bool(self.influx_token.get_secret_value()),
                "neo4j_password": bool(self.neo4j_password.get_secret_value()),
            },
            "enable_external_apis": self.enable_external_apis,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def load_yaml(name: str) -> dict[str, Any]:
    with open(CONFIG_DIR / name, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def datasets_cfg() -> dict[str, Any]:
    return load_yaml("datasets.yaml")


def database_cfg() -> dict[str, Any]:
    return load_yaml("database.yaml")


def scoring_cfg() -> dict[str, Any]:
    return load_yaml("scoring.yaml")


def benchmarks_cfg() -> dict[str, Any]:
    return load_yaml("benchmarks.yaml")
