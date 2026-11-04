"""InfluxDB 2.x access for continuous USGS observations."""
from __future__ import annotations

import threading

from influxdb_client import BucketRetentionRules, InfluxDBClient

from config.settings import database_cfg, get_settings
from backend.core.errors import DatabaseUnavailable

_CLIENT: InfluxDBClient | None = None
_LOCK = threading.Lock()


def client() -> InfluxDBClient:
    global _CLIENT
    s = get_settings()
    with _LOCK:
        if _CLIENT is None:
            _CLIENT = InfluxDBClient(url=s.influx_url, token=s.influx_token.get_secret_value(), org=s.influx_org,
                                     timeout=database_cfg()["influxdb"]["query_timeout_ms"])
    try:
        if not _CLIENT.ping():
            raise ConnectionError("ping failed")
    except Exception as exc:
        raise DatabaseUnavailable(f"InfluxDB unreachable: {exc}",
                                  remediation="Start InfluxDB (docker compose up -d influxdb); check INFLUX_URL/TOKEN/ORG") from exc
    return _CLIENT


def measurement() -> str:
    return database_cfg()["influxdb"]["measurement"]


def initialize() -> dict:
    s = get_settings()
    c = client()
    api = c.buckets_api()
    bucket = api.find_bucket_by_name(s.influx_bucket)
    rules = BucketRetentionRules(type="expire", every_seconds=s.influx_retention_days * 86400) \
        if s.influx_retention_days > 0 else None
    if bucket is None:
        org = next((o for o in c.organizations_api().find_organizations() if o.name == s.influx_org), None)
        if org is None:
            raise DatabaseUnavailable(f"InfluxDB org '{s.influx_org}' not found",
                                      remediation="Set INFLUX_ORG to the organization created at InfluxDB setup")
        bucket = api.create_bucket(bucket_name=s.influx_bucket, org_id=org.id,
                                   retention_rules=[rules] if rules else [])
        created = True
    else:
        created = False
    return {"bucket": s.influx_bucket, "created": created,
            "retention_days": s.influx_retention_days or "infinite"}


def health() -> dict:
    try:
        c = client()
        h = c.health()
        return {"status": "up" if h.status == "pass" else "degraded", "version": h.version}
    except DatabaseUnavailable as exc:
        return {"status": "down", "error": exc.message, "remediation": exc.remediation}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
