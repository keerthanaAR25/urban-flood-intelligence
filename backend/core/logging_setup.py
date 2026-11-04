"""Structured logging with rotation."""
from __future__ import annotations

import json
import logging
import logging.handlers

from config.settings import PROJECT_ROOT, get_settings

LOG_DIR = PROJECT_ROOT / "logs"
_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("job_id", "source", "stage", "db"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(get_settings().log_level.upper())
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    rotating = logging.handlers.RotatingFileHandler(LOG_DIR / "ufi.log", maxBytes=10_000_000,
                                                    backupCount=5, encoding="utf-8")
    rotating.setFormatter(JsonFormatter())
    root.addHandler(console)
    root.addHandler(rotating)
    for noisy in ("urllib3", "pymongo", "httpx", "rasterio", "pyogrio", "fiona"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("neo4j").setLevel(logging.ERROR)  # schema notices on empty relationship types
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(name)


def tail_log(lines: int = 200, level: str | None = None) -> list[dict]:
    path = LOG_DIR / "ufi.log"
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        content = fh.readlines()[-lines * 3:]
    out = []
    for line in content:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            rec = {"msg": line.strip()}
        if level and rec.get("level") != level.upper():
            continue
        out.append(rec)
    return out[-lines:]
