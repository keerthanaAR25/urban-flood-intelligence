from backend.discovery.classifier import bbox_overlap, classify
from backend.discovery.inventory import discover


def test_discover_classifies_sources_by_content(isolated_settings, dataset_root):
    r = discover(dataset_root)
    src = r["sources"]
    assert src["tiger_roads"]["status"] in ("READY", "READY_WITH_WARNINGS")
    assert src["noaa_storm_events"]["file_count"] == 1
    assert src["acs_b01003"]["file_count"] == 1
    assert src["osm_facilities"]["file_count"] == 2
    assert src["usgs_timeseries"]["file_count"] == 1
    assert src["sen1floods11"]["file_count"] == 12
    # county-level ACS limitation is reported, not hidden
    assert any("county-level" in n for n in src["acs_b01003"]["notes"])


def test_discovery_reports_missing_and_issues(isolated_settings, dataset_root):
    r = discover(dataset_root)
    hosp = next(f for f in r["files"] if f["name"] == "hospital.geojson")
    assert any("no geometry" in i for i in hosp["info"]["issues"])
    roads = next(f for f in r["files"] if f["name"].endswith("roads.shp"))
    assert roads["info"]["crs"] and roads["info"]["feature_count"] == 40
    assert roads["coverage"]["in_study_area"] is True


def test_missing_data_root(isolated_settings, tmp_path):
    r = discover(tmp_path / "nope")
    assert r["exists"] is False and "remediation" in r


def test_duplicate_detection(isolated_settings, tmp_path, dataset_root):
    import shutil
    root = tmp_path / "dup"
    shutil.copytree(dataset_root / "OpenStreetMap-SQL(hospital)", root / "a")
    shutil.copytree(dataset_root / "OpenStreetMap-SQL(hospital)", root / "b")
    r = discover(root)
    assert len(r["duplicates"]) == 2


def test_classifier_unrecognized_table():
    assert classify("x.csv", {"kind": "table", "columns": ["foo", "bar"]}) == "table_other"


def test_bbox_overlap():
    assert bbox_overlap([0, 0, 1, 1], [2, 2, 3, 3]) == 0.0
    assert abs(bbox_overlap([0, 0, 2, 2], [1, 1, 3, 3]) - 0.25) < 1e-9
    assert bbox_overlap(None, [0, 0, 1, 1]) is None
