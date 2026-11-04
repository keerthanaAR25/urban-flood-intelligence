# Methodology

## Evidence semantics (the system keeps these distinct)

| Term | Meaning in this system |
|---|---|
| Flood evidence | A geometry in `core.flood_extents`, tagged with type and confidence |
| Geometric road exposure | The road line intersects flood evidence (`road_exposure`). This is **not** a statement that the road is impassable |
| Estimated accessibility impact | Share of candidate access roads that are exposed, plus network isolation under a worst-case assumption (`accessibility.status = estimated`) |
| Verified accessibility loss | **Never produced.** It would require observed closures or a routing model with depth/elevation |
| Potential population exposure | A population area intersects flood evidence |
| Estimated population exposure | Area-weighted overlay assuming uniform density inside each tract or block group |
| Population served | **Not computed.** No service-catchment data exist; `LOCATED_IN` is containment only |
| Gauge severity | Percentile of the peak gage height or discharge within the station's loaded record. Not flood depth |

## Flood evidence sources and default confidence

| Evidence | Default confidence |
|---|---|
| User-supplied polygons | 0.85 |
| SAR-derived extents (Sen1Floods11) | 0.75 |
| NOAA reported-location buffers (1 km) | 0.35 |

All values are configurable in `config/datasets.yaml`. These are documented prior weights, not calibrated
probabilities.

## Spatial derivations (PostGIS)

* **Road exposure:** `ST_Intersects`, then `ST_Length(ST_Transform(ST_Intersection(road, flood), 32615))`.
  The percentage is relative to the road's UTM length.
* **Facility exposure:** `ST_DWithin(geography, exposure_buffer_m)`. A facility is "within" if its point or
  original footprint intersects the evidence.
* **Candidate access roads:** roads within `access_road_radius_m` (150 m) of the facility point.
  Confidence = `max(0.2, 1 − d/radius)`.
* **Accessibility (estimated):**
  1. Build a road graph from TIGER line endpoints snapped to 6 decimal places.
  2. Remove every exposed segment (worst case: exposure treated as closure).
  3. A facility is "isolated" if its access roads touched the main component before removal and none do after.
  * Limitations: there are no turn restrictions, one-way or grade-separation data, so this is an estimate only.
* **Population overlay:** for tract and block-group areas only.
  `estimated = population × overlap_area / area`, computed in UTM 15N.

## Priority score

* `score = Σ w_i·x_i / Σ_available w_i`, with every factor `x_i ∈ [0,1]`. Weights are in `config/scoring.yaml`.
* **Missing factors** are excluded from both the numerator and the denominator and listed as missing. They are
  never imputed.
* `evidence_completeness = Σ_available w_i / Σ w_i`. A facility is **withheld** when:
  * `flood_exposure` (required) is missing, or
  * completeness falls below `min_evidence_completeness`.
* **Double counting:**
  * `graph_dependency` counts distinct flood areas, while `access_impact` uses road shares.
  * Spearman correlations between all factor pairs are reported, with a warning at |ρ| ≥ 0.8.
* **Sensitivity:**
  * One-at-a-time ±20% weight perturbation, reporting Kendall τ and top-k overlap.
  * 200 Monte-Carlo draws from a Dirichlet distribution around the baseline (concentration 50), reporting each
    facility's min, mean and max rank.
* **Explanations:** each ranked facility gets a text explanation listing each factor's value and contribution,
  the concrete evidence (distance, evidence type, exposed and total access roads, gauge percentile) and the
  factors that were missing.

## Satellite (Sen1Floods11)

* **Input:** S1Hand (band 1 = VV dB, band 2 = VH dB); LabelHand (−1 nodata, 0 dry, 1 water).
* **Pairing:** images and labels are matched by chip ID. Pairs are rejected if shape, CRS or transform differ.
* **Splits:** grouped by event when there are at least 3 events. Otherwise the split is chip-level and carries an
  explicit leakage warning. The seed is fixed (42).
* **Methods:**
  * M0: per-chip Otsu threshold on VV.
  * M1: a global VV threshold tuned on train for water-class F1, refined on validation, reported on test.
* **Metrics:** per-class precision, recall, F1 and IoU, accuracy, mean IoU, confusion matrix and per-chip water
  metrics.
* **Outputs:** georeferenced GeoTIFF masks; vectorized polygons loaded as `sar_derived`. Polygons smaller than
  900 m² are dropped as speckle. Extents outside Harris County are stored with `in_study_area = false` and
  excluded from impact analysis.
* **Why no U-Net:** with tens of hand-labelled chips, a deep model cannot be trained and independently
  evaluated in a defensible way. The baselines are reported instead.
