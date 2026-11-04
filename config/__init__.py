"""Isolate Python geospatial libraries from PostGIS's PROJ/GDAL environment variables.

The Windows PostGIS installer sets PROJ_LIB / GDAL_DATA system-wide to its own older data,
which breaks rasterio/pyproj CRS lookups ("proj.db ... from another PROJ installation").
rasterio and pyproj ship their own data, so the variables are removed for this Python
process only. PostgreSQL/PostGIS itself is unaffected."""
import os

for _var in ("PROJ_LIB", "PROJ_DATA", "GDAL_DATA", "GDAL_DRIVER_PATH"):
    _val = os.environ.get(_var, "")
    if "postgresql" in _val.lower() or "postgis" in _val.lower():
        os.environ.pop(_var, None)
