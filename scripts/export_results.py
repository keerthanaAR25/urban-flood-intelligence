"""Export analytical tables to results/exports (CSV + GeoJSON)."""
import _bootstrap  # noqa: F401
import json

import pandas as pd

from config.settings import get_settings
from backend.api.common import features, jsonable
from backend.database.postgres.connection import query

out = get_settings().resolved_results_root() / "exports"
out.mkdir(parents=True, exist_ok=True)
tables = {
    "facility_exposure": ("SELECT e.*, f.name, f.facility_type FROM analytics.facility_exposure e "
                          "JOIN core.facilities f ON f.canonical_id=e.facility_canonical_id", None),
    "road_exposure": ("SELECT e.*, ST_AsGeoJSON(r.geom,6)::json geometry FROM analytics.road_exposure e "
                      "JOIN core.roads r ON r.canonical_id=e.road_canonical_id", "geometry"),
    "flood_extents": ("SELECT canonical_id, extent_type, source_ref, confidence, derivation, in_study_area, area_m2, "
                      "ST_AsGeoJSON(geom,6)::json geometry FROM core.flood_extents", "geometry"),
    "accessibility": ("SELECT * FROM analytics.accessibility", None),
    "population_exposure": ("SELECT * FROM analytics.population_exposure", None),
    "event_station_links": ("SELECT * FROM analytics.event_station_links", None),
}
for name, (sql, geom) in tables.items():
    rows = query(sql)
    pd.DataFrame([{k: v for k, v in r.items() if k != "geometry"} for r in rows]).to_csv(out / f"{name}.csv", index=False)
    if geom:
        (out / f"{name}.geojson").write_text(json.dumps(jsonable(features(rows))))
    print(f"{name}: {len(rows)} rows")
print(f"-> {out}")
