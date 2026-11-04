from datetime import datetime, timezone

import pytest

from backend.ingestion.noaa_parser import iter_documents, parse_damage, row_to_document
from backend.ingestion.postgres_ingest import _census_int, clean_geometry, facility_type_of, osm_source_id, parse_acs_b01003
from backend.ingestion.usgs_parser import Observation, Rejected, normalize_site, parse_any
from backend.utils.ids import canonical_id, parse_canonical_id
from backend.utils.timeutils import localize_to_utc, noaa_datetime_utc, to_utc


def test_canonical_ids_are_deterministic_and_validated():
    a = canonical_id("road", "tiger", "110 0")
    assert a == canonical_id("road", "tiger", "110 0") == "uf:road:tiger:110_0"
    assert parse_canonical_id(a)["entity_type"] == "road"
    with pytest.raises(ValueError):
        canonical_id("road", "tiger", "nan")
    with pytest.raises(ValueError):
        canonical_id("spaceship", "x", "1")


def test_noaa_time_to_utc():
    assert noaa_datetime_utc("202505", "3", "1400", "CST-6") == datetime(2025, 5, 3, 20, 0, tzinfo=timezone.utc)
    assert noaa_datetime_utc("202505", "3", "1400", "garbage") is None


def test_damage_parsing_unknown_is_not_zero():
    assert parse_damage("25.00K") == 25000
    assert parse_damage("1.5M") == 1_500_000
    assert parse_damage("") is None and parse_damage(None) is None


def test_noaa_document_preserves_raw_and_location_rules():
    row = {"EVENT_ID": "1", "EPISODE_ID": "2", "EVENT_TYPE": "Flood", "BEGIN_YEARMONTH": "202501", "BEGIN_DAY": "1",
           "BEGIN_TIME": "0", "CZ_TIMEZONE": "CST-6", "BEGIN_LAT": "", "BEGIN_LON": "", "STATE": "TEXAS"}
    doc, issues = row_to_document(row, "f.csv", 7)
    assert doc["_id"] == "uf:storm_event:noaa:1" and "location" not in doc
    assert doc["raw"]["EVENT_TYPE"] == "Flood" and doc["provenance"]["row_number"] == 7
    assert "no valid begin coordinates" in doc["quality"]["issues"]
    none, why = row_to_document({"EVENT_TYPE": "Flood"}, "f.csv", 1)
    assert none is None and why


def test_noaa_study_area_filter(dataset_root):
    path = next((dataset_root / "StormEvents_details-MongoDB").glob("*.csv"))
    out = list(iter_documents(path, "study_area", "TEXAS", ["HARRIS"], 1000))
    in_scope = [d for d, _, _, s in out if s]
    assert len(out) == 5 and len(in_scope) == 3      # Ohio and HARRISON (TX) rows excluded
    assert all(d["cz_name"] == "HARRIS" for d in in_scope)
    assert all(d["state"] == "TEXAS" for d in in_scope)


def test_usgs_rdb_parsing_keeps_missing_missing(dataset_root):
    items = list(parse_any(dataset_root / "TimeseriesUSGS-InfluxDB" / "continuous.rdb", {"00065": "ft"}))
    obs = [i for i in items if isinstance(i, Observation)]
    rej = [i for i in items if isinstance(i, Rejected)]
    assert len(obs) == 95 and len(rej) == 1          # one blank gage height -> rejected, not imputed
    assert obs[0].site_id == "08074000" and obs[0].ts_utc.tzinfo is not None
    gh = [o for o in obs if o.parameter_code == "00065"]
    assert gh[0].ts_utc == datetime(2025, 5, 3, 5, 0, tzinfo=timezone.utc)   # CDT = UTC-5


def test_usgs_ogc_csv(tmp_path):
    p = tmp_path / "obs.csv"
    p.write_text("monitoring_location_id,parameter_code,time,value,unit_of_measure\n"
                 "USGS-08074000,00065,2025-05-03T14:00:00+00:00,21.5,ft\n"
                 "USGS-08074000,00065,2025-05-03 14:15:00,21.6,ft\n"
                 "USGS-08074000,00065,2025-05-03T14:30:00Z,,ft\n")
    items = list(parse_any(p, {}))
    assert sum(isinstance(i, Observation) for i in items) == 1   # naive ts and blank value rejected
    assert normalize_site("USGS-08074000") == "08074000"


def test_timezone_helpers():
    assert to_utc("2025-01-01 00:00") is None
    assert localize_to_utc("2025-01-01 00:00", "CST").hour == 6


def test_acs_parsing_two_header_rows_and_annotations(dataset_root):
    df, issues = parse_acs_b01003(dataset_root / "ACS_Population_SQL" / "ACSDT5Y2024.B01003-Data.csv")
    assert len(df) == 1 and not issues
    r = df.iloc[0]
    assert r.geoid == "48201" and r.summary_level == "050" and r.total_population == 4835125
    assert r.moe is None or str(r.moe) == "nan"
    assert _census_int("-666666666") is None and _census_int("1,234") == 1234


def test_osm_helpers():
    assert osm_source_id({"@id": "node/5"}, None) == "node/5"
    assert osm_source_id({"osm_id": 7, "osm_type": "way"}, None) == "way/7"
    assert facility_type_of({"amenity": "hospital"}, "x") == "hospital"
    assert facility_type_of({}, "shelter") == "shelter_unverified"
    assert facility_type_of({"amenity": "shelter"}, "x") == "shelter_unverified"
    assert facility_type_of({"amenity": "shelter", "emergency": "shelter"}, "x") == "shelter"
    assert facility_type_of({"social_facility": "shelter", "amenity": "social_facility"}, "x") == "shelter"


def test_non_emergency_shelters_excluded():
    from backend.ingestion.postgres_ingest import non_emergency_reason
    assert non_emergency_reason({"amenity": "shelter", "shelter_type": "public_transport"}) == "shelter_type=public_transport"
    assert non_emergency_reason({"amenity": "shelter", "shelter_type": "picnic_shelter"})
    assert non_emergency_reason({"highway": "bus_stop", "amenity": "shelter"}) == "public transport stop"
    assert non_emergency_reason({"amenity": "shelter"}) is None
    assert non_emergency_reason({"amenity": "shelter", "shelter_type": "picnic_shelter", "emergency": "shelter"}) is None
    assert facility_type_of({}, "misc") is None


def test_geometry_cleaning():
    from shapely.geometry import LineString, Point, Polygon
    bow = Polygon([(0, 0), (1, 1), (1, 0), (0, 1), (0, 0)])
    g, why = clean_geometry(bow, "polygon")
    assert g is not None and g.is_valid and g.geom_type == "MultiPolygon"
    assert clean_geometry(None, "line") == (None, "missing geometry")
    assert clean_geometry(Point(0, 0), "line")[0] is None
    assert clean_geometry(LineString([(0, 0), (1, 1)]), "line")[0].geom_type == "MultiLineString"
