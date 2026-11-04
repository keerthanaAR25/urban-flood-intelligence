"""MongoDB access: flexible storm-event documents."""
from __future__ import annotations

import threading

from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from config.settings import database_cfg, get_settings
from backend.core.errors import DatabaseUnavailable

_CLIENT: MongoClient | None = None
_LOCK = threading.Lock()


def client() -> MongoClient:
    global _CLIENT
    with _LOCK:
        if _CLIENT is None:
            _CLIENT = MongoClient(get_settings().mongo_uri.get_secret_value(),
                                  serverSelectionTimeoutMS=database_cfg()["mongodb"]["server_selection_timeout_ms"],
                                  tz_aware=True)
    return _CLIENT


def db() -> Database:
    try:
        c = client()
        c.admin.command("ping")
        return c[get_settings().mongo_db]
    except PyMongoError as exc:
        raise DatabaseUnavailable(f"MongoDB unreachable: {exc}",
                                  remediation="Start MongoDB (docker compose up -d mongodb) and check MONGO_URI") from exc


def events():
    return db()[database_cfg()["mongodb"]["events_collection"]]


# Validator is permissive on purpose: it guarantees identity + provenance without rejecting legitimate
# source variability (extra/missing optional NOAA fields).
EVENT_VALIDATOR = {"$jsonSchema": {
    "bsonType": "object",
    "required": ["_id", "event_id", "provenance", "raw"],
    "properties": {
        "_id": {"bsonType": "string", "pattern": "^uf:storm_event:"},
        "event_id": {"bsonType": "string"},
        "event_type": {"bsonType": ["string", "null"]},
        "begin_time_utc": {"bsonType": ["date", "null"]},
        "end_time_utc": {"bsonType": ["date", "null"]},
        "damage_property_usd": {"bsonType": ["double", "int", "long", "null"]},
        "location": {"bsonType": "object", "required": ["type", "coordinates"]},
        "raw": {"bsonType": "object"},
        "provenance": {"bsonType": "object", "required": ["source_file", "row_number"]},
    }}}


def initialize() -> dict:
    d = db()
    name = database_cfg()["mongodb"]["events_collection"]
    if name not in d.list_collection_names():
        d.create_collection(name, validator=EVENT_VALIDATOR, validationLevel="moderate")
    else:
        d.command("collMod", name, validator=EVENT_VALIDATOR, validationLevel="moderate")
    col = d[name]
    col.create_index("event_id", unique=True)
    col.create_index("episode_id")
    col.create_index([("event_type", 1), ("begin_time_utc", -1)])
    col.create_index("begin_time_utc")
    col.create_index([("state", 1), ("cz_name", 1)])
    col.create_index("damage_property_usd")
    col.create_index([("location", "2dsphere")], sparse=True)
    col.create_index([("event_narrative", "text"), ("episode_narrative", "text")], name="narrative_text")
    return {"collection": name, "indexes": sorted(col.index_information().keys())}


def health() -> dict:
    try:
        d = db()
        info = d.client.server_info()
        return {"status": "up", "version": info.get("version"),
                "collections": d.list_collection_names()}
    except DatabaseUnavailable as exc:
        return {"status": "down", "error": exc.message, "remediation": exc.remediation}
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
