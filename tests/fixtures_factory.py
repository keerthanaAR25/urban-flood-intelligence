"""Builds SMALL SYNTHETIC files that mimic the real source formats, for automated tests only.
These are test fixtures - never used by production paths and never presented as research data."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np


def make_dataset_tree(root: Path) -> Path:
    import geopandas as gpd
    from shapely.geometry import LineString
    root.mkdir(parents=True, exist_ok=True)

    # TIGER-like roads in Harris County (grid around downtown Houston), EPSG:4269 like real TIGER
    roads_dir = root / "roads-PostreSQL"
    roads_dir.mkdir(exist_ok=True)
    lines, attrs = [], []
    x0, y0, step = -95.40, 29.74, 0.01
    k = 0
    for i in range(5):
        for j in range(4):
            lines.append(LineString([(x0 + i * step, y0 + j * step), (x0 + i * step, y0 + (j + 1) * step)]))
            attrs.append({"LINEARID": f"1100{k:06d}", "FULLNAME": f"N St {i}", "RTTYP": "M", "MTFCC": "S1400"}); k += 1
            lines.append(LineString([(x0 + j * step, y0 + i * step), (x0 + (j + 1) * step, y0 + i * step)]))
            attrs.append({"LINEARID": f"1100{k:06d}", "FULLNAME": f"E Ave {i}", "RTTYP": "M", "MTFCC": "S1400"}); k += 1
    gpd.GeoDataFrame(attrs, geometry=lines, crs="EPSG:4269").to_file(roads_dir / "tl_2025_48201_roads.shp")

    fac_dir = root / "OpenStreetMap-SQL(hospital)"
    fac_dir.mkdir(exist_ok=True)
    hosp = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": "node/1", "properties": {"@id": "node/1", "amenity": "hospital", "name": "Test General", "beds": "120"},
         "geometry": {"type": "Point", "coordinates": [-95.385, 29.755]}},
        {"type": "Feature", "id": "way/2", "properties": {"@id": "way/2", "amenity": "hospital", "name": "Far Hospital"},
         "geometry": {"type": "Polygon", "coordinates": [[[-95.20, 29.95], [-95.199, 29.95], [-95.199, 29.951], [-95.20, 29.951], [-95.20, 29.95]]]}},
        {"type": "Feature", "id": "node/3", "properties": {"amenity": "hospital"}, "geometry": None},
    ]}
    shel = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"@id": "node/10", "amenity": "shelter", "name": "Shelter A"},
         "geometry": {"type": "Point", "coordinates": [-95.372, 29.762]}},
        {"type": "Feature", "properties": {"@id": "node/11", "amenity": "shelter", "name": "Shelter A"},
         "geometry": {"type": "Point", "coordinates": [-95.3721, 29.7621]}},   # spatial+name duplicate
        {"type": "Feature", "properties": {"@id": "node/12", "amenity": "shelter", "shelter_type": "public_transport"},
         "geometry": {"type": "Point", "coordinates": [-95.37, 29.75]}},       # bus shelter: must be excluded
    ]}
    (fac_dir / "hospital.geojson").write_text(json.dumps(hosp))
    (fac_dir / "shelter.geojson").write_text(json.dumps(shel))

    acs_dir = root / "ACS_Population_SQL"
    acs_dir.mkdir(exist_ok=True)
    (acs_dir / "ACSDT5Y2024.B01003-Data.csv").write_text(
        'GEO_ID,NAME,B01003_001E,B01003_001M,\n'
        '"Geography","Geographic Area Name","Estimate!!Total","Margin of Error!!Total",\n'
        '"0500000US48201","Harris County, Texas","4835125","*****",\n')
    (acs_dir / "ACSDT5Y2024.B01003-Table-Notes.txt").write_text("Table B01003 Total Population notes")

    noaa_dir = root / "StormEvents_details-MongoDB"
    noaa_dir.mkdir(exist_ok=True)
    cols = ["BEGIN_YEARMONTH", "BEGIN_DAY", "BEGIN_TIME", "END_YEARMONTH", "END_DAY", "END_TIME", "EPISODE_ID",
            "EVENT_ID", "STATE", "STATE_FIPS", "YEAR", "MONTH_NAME", "EVENT_TYPE", "CZ_TYPE", "CZ_FIPS", "CZ_NAME",
            "WFO", "BEGIN_DATE_TIME", "CZ_TIMEZONE", "END_DATE_TIME", "INJURIES_DIRECT", "INJURIES_INDIRECT",
            "DEATHS_DIRECT", "DEATHS_INDIRECT", "DAMAGE_PROPERTY", "DAMAGE_CROPS", "SOURCE", "MAGNITUDE",
            "FLOOD_CAUSE", "BEGIN_LAT", "BEGIN_LON", "END_LAT", "END_LON", "EPISODE_NARRATIVE", "EVENT_NARRATIVE"]
    rows = [
        ["202505", "3", "1400", "202505", "3", "1830", "900", "1001", "TEXAS", "48", "2025", "May", "Flash Flood", "C",
         "201", "HARRIS", "HGX", "03-MAY-25 14:00:00", "CST-6", "03-MAY-25 18:30:00", "0", "0", "0", "0", "25.00K",
         "0.00K", "Public", "", "Heavy Rain", "29.76", "-95.38", "29.765", "-95.375", "Storm complex", "Water over roads near downtown"],
        ["202506", "10", "0900", "202506", "10", "1100", "901", "1002", "TEXAS", "48", "2025", "June", "Flood", "C",
         "201", "HARRIS", "HGX", "10-JUN-25 09:00:00", "CST-6", "10-JUN-25 11:00:00", "0", "0", "0", "0", "",
         "", "Law Enforcement", "", "", "", "", "", "", "", "Street flooding reported"],
        ["202506", "11", "0900", "202506", "11", "1100", "902", "1003", "OHIO", "39", "2025", "June", "Flood", "C",
         "1", "ADAMS", "ILN", "11-JUN-25 09:00:00", "EST-5", "11-JUN-25 11:00:00", "0", "0", "0", "0", "1.5M",
         "", "Public", "", "", "38.8", "-83.5", "", "", "", "Out of area"],
        ["202508", "2", "0100", "202508", "2", "0300", "904", "1005", "TEXAS", "48", "2025", "August", "Flash Flood", "C",
         "203", "HARRISON", "SHV", "02-AUG-25 01:00:00", "CST-6", "02-AUG-25 03:00:00", "0", "0", "0", "0", "",
         "", "Public", "", "", "32.5", "-94.4", "", "", "", "Must NOT be matched by HARRIS"],
        ["202507", "1", "0100", "202507", "1", "0200", "903", "1004", "TEXAS", "48", "2025", "July", "Hail", "C",
         "201", "HARRIS", "HGX", "01-JUL-25 01:00:00", "CST-6", "01-JUL-25 02:00:00", "0", "0", "0", "0", "0.00K",
         "", "Spotter", "1.00", "", "29.8", "-95.4", "", "", "", "Hail"],
    ]
    import csv
    with open(noaa_dir / "StormEvents_details-ftp_v1.0_d2025_c20250901.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(rows)

    usgs_dir = root / "TimeseriesUSGS-InfluxDB"
    usgs_dir.mkdir(exist_ok=True)
    rdb = ["# Data provided for site 08074000", "#    TS   parameter     Description",
           "agency_cd\tsite_no\tdatetime\ttz_cd\t1234_00065\t1234_00065_cd\t5678_00060\t5678_00060_cd",
           "5s\t15s\t20d\t6s\t14n\t10s\t14n\t10s"]
    for h in range(48):
        day, hr = 3 + h // 24, h % 24
        gh = "" if h == 5 else f"{20 + 5 * np.sin(h / 6):.2f}"
        rdb.append(f"USGS\t08074000\t2025-05-{day:02d} {hr:02d}:00\tCDT\t{gh}\tP\t{300 + 10 * h}\tP")
    (usgs_dir / "continuous.rdb").write_text("\n".join(rdb) + "\n")

    sat_dir = root / "S1hand-satellite-MLDL"
    sat_dir.mkdir(exist_ok=True)
    make_sen1_chips(sat_dir, n=6)
    return root


def make_sen1_chips(out: Path, n: int = 6, with_labels: bool = True, seed: int = 0) -> None:
    import rasterio
    from rasterio.transform import from_origin
    rng = np.random.default_rng(seed)
    for i in range(n):
        event = "USA" if i % 2 == 0 else "Bolivia"
        label = np.zeros((64, 64), dtype=np.int16)
        label[16:48, 10:40] = 1
        label[0:4, :] = -1
        vv = np.where(label == 1, rng.normal(-20, 1.5, label.shape), rng.normal(-8, 2.0, label.shape)).astype("float32")
        vh = (vv - 6).astype("float32")
        tr = from_origin(-95.40 + i * 0.01, 29.80, 0.0001, 0.0001)
        prof = dict(driver="GTiff", height=64, width=64, crs="EPSG:4326", transform=tr)
        with rasterio.open(out / f"v1.1_data_flood_events_HandLabeled_S1Hand_{event}_{1000 + i}_S1Hand.tif", "w",
                           count=2, dtype="float32", **prof) as ds:
            ds.write(vv, 1); ds.write(vh, 2)
        if with_labels:
            with rasterio.open(out / f"v1.1_data_flood_events_HandLabeled_LabelHand_{event}_{1000 + i}_LabelHand.tif",
                               "w", count=1, dtype="int16", nodata=-1, **prof) as ds:
                ds.write(label, 1)
