# Limitations and reproducibility

## What this prototype does not claim

* It is not an operational emergency system. It makes no dispatch, closure or evacuation decisions (PPT slide 24).
* **No verified accessibility loss.** Road exposure is geometric; accessibility is a worst-case topological
  estimate on TIGER lines.
* **No "population served".** Service catchments are not available in the sources.
* Evidence confidences and criticality weights are documented assumptions, not calibrated values.
* NOAA buffers are proxies around reported locations; they are not inundation maps.
* Benchmark results are specific to the machine, dataset and configuration used, and cannot be assumed to
  generalize.

## Known data constraints (from the supplied file listing; confirm with the discovery report)

* **ACS file of about 1 KB:** most likely county-level only, so no sub-county population exposure. Fix: download
  B01003 for all tracts in Harris County, plus `tl_2025_48_tract.shp`.
* **Sen1Floods11:** the folder name suggests S1Hand images only. Without LabelHand chips, no accuracy metrics can
  be computed. Sen1Floods11 does not cover Harris County, so the chips support method validation only.
* **USGS station coordinates** come only from metadata files that contain them. Without coordinates, stations
  are linked to events at county level only, with low confidence.
* **TIGER roads** lack one-way and turn data.

## Verification status of this delivery

See `docs/verification/IMPLEMENTATION_VERIFICATION_REPORT.md`.
* MongoDB, InfluxDB and Neo4j code was **not executed against live servers** in the build environment.
* No result was produced from the real datasets in the build environment.

## Reproducibility

* Pinned minimum versions are listed in `requirements.txt`.
* Database images are pinned in `docker-compose.yml` (`postgis/postgis:16-3.4`, `mongo:7.0`, `influxdb:2.7`,
  `neo4j:5.20`).
* Seeds are fixed: satellite split = 42, Monte-Carlo sensitivity = 42.
* All parameters live in `config/*.yaml`. Each ranking run stores its weights and parameters, and each
  integration run stores its tolerances.
* Input files are fingerprinted with SHA-256 in `integ.source_files` and `results/inventory/inventory.json`.
* `RUN_MODE` is recorded with every job, run, ranking and benchmark.
