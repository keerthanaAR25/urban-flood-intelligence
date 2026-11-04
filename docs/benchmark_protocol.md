# Benchmark protocol (PPT objective O7, slides 20 and 23)

## Design

The research question from slide 20 is whether workload specialization yields measurable benefits that justify
the integration complexity. Every specialized-store workload is therefore paired with a **single-database
alternative** in PostgreSQL, run over the same data:

| Group | Specialized | Alternative | Semantics note |
|---|---|---|---|
| ts_range, ts_hourly_mean, ts_daily_max_all | InfluxDB (Flux) | `bench.water_observations` (`date_bin`) | identical windows (epoch origin) |
| ts_ingest | InfluxDB write | PostgreSQL temp-table insert | durability semantics differ (reported) |
| ev_filter, ev_type_agg, ev_insert | MongoDB | `bench.storm_event_docs` JSONB + expression indexes | identical filters |
| ev_text | MongoDB text index | `tsvector` without an index | OR vs AND semantics: compare latency, not results |
| gr_single_hop, gr_two_hop, gr_multi_hop, gr_rel_agg | Neo4j Cypher | `bench.graph_edges` self-joins / recursive CTE | same edges, same depth |

* PostGIS-only spatial workloads (`sp_*`) cover the natural-fit workload of slide 19.
* Integration workloads (`int_*`) measure integration overhead: event sync, temporal alignment, spatial
  derivation, graph sync and the full pipeline.

## Procedure

1. Load the data, run integration, then `python scripts/run_benchmarks.py --prepare` to build the mirrors.
2. For each workload and scale (fraction of the loaded time span or result limit): run `warmup` unmeasured
   trials, then `repetitions` measured trials. Defaults are 2 and 10; integration workloads use 3.
3. Each trial records latency (`perf_counter`), rows returned, success, and the error if any.
4. Per-workload statistics:
   * n, mean, median, std, min, max.
   * p90 only when n ≥ 10, p95 when n ≥ 20, p99 when n ≥ 100.
   * Failure rate and throughput (rows per second at median latency).
5. Environment snapshot: Python and OS versions, database versions and health, PostgreSQL counts and indexes,
   MongoDB stats and indexes, Neo4j graph stats.
6. Outputs are written to `results/benchmarks/experiment_<id>.json`, `trials_<id>.csv` and `summary_<id>.csv`,
   and the trials are also stored in `bench.results`.

## Rules

* Workloads are compared head-to-head **only within a comparable group**, and the comparison reports whether the
  row counts match.
* A workload whose database is unreachable is recorded as **NOT EXECUTED**. Numbers are never estimated.
* Report absolute numbers together with the trade-offs: storage (`/postgres/summary` table sizes, MongoDB
  `collStats`, InfluxDB series cardinality), operational complexity, and synchronization lag.
* Do not generalize from a single machine or dataset size. Run several scales: 0.1, 0.25, 0.5 and 1.0.
* Restart the stores between experiments, or report warm caches, when cold-start effects matter.
