"""Page 1 - Executive Overview (entry point: streamlit run frontend/dashboard.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import safe
from frontend.components.ui import PALETTE, badge, footer, mode_banner, page, show_error, table

page("Urban Flood Intelligence — Executive Overview",
     "Requirement-driven polyglot data architecture · Harris County, Texas experimental study area")
mode_banner()

health, err = safe("/health")
if err:
    show_error(err, "Backend")
    st.stop()

st.markdown(f"**System health:** {badge(health['overall'])} &nbsp; {health['databases_up']}/4 databases up",
            unsafe_allow_html=True)
cols = st.columns(4)
roles = {"postgres": "PostgreSQL + PostGIS · structured/spatial hub", "mongodb": "MongoDB · flexible event documents",
         "influxdb": "InfluxDB · continuous time series", "neo4j": "Neo4j · multi-hop relationships"}
for col, (k, v) in zip(cols, health["databases"].items()):
    with col:
        st.markdown(f"<div class='ufi-card'><b>{k}</b><br/>{badge(v.get('status'))}<br/>"
                    f"<span class='ufi-muted'>{roles[k]}<br/>{v.get('version') or v.get('error', '')[:90]}</span></div>",
                    unsafe_allow_html=True)

st.markdown("### Data loaded")
inv, _ = safe("/datasets")
pg, pg_err = safe("/postgres/summary")
c = st.columns(6)
c[0].metric("Dataset files discovered", inv["file_count"] if inv else "—")
if pg:
    k = pg["counts"]
    c[1].metric("Roads", f"{k['roads']:,}")
    c[2].metric("Hospitals / shelters", f"{k['hospitals']} / {k['shelters']}")
    c[3].metric("Population areas (with geometry)", f"{k['population_estimates']} ({k['population_areas_with_geometry']})")
    c[4].metric("Flood evidence in study area", k["flood_extents_in_study_area"])
    c[5].metric("Stations (with coords)", f"{k['stations']} ({k['stations_with_coordinates']})")
    c2 = st.columns(4)
    c2[0].metric("Roads geometrically exposed", k["exposed_roads"])
    c2[1].metric("Facilities near flood evidence", k["exposed_facilities"])
    epop = k["estimated_exposed_population"]
    c2[2].metric("Estimated exposed population", f"{epop:,.0f}" if epop is not None else "not computable")
elif pg_err:
    show_error(pg_err, "PostgreSQL")
mongo, _ = safe("/mongo/stats")
c2b = st.columns(3) if not pg else [c2[3]]
c2b[0].metric("Storm-event documents (MongoDB)", mongo["aggregates"]["total"] if mongo else "unavailable")
neo, _ = safe("/neo4j/stats")
influx, _ = safe("/influx/catalog")
c3 = st.columns(3)
c3[0].metric("Graph nodes", sum(n["n"] for n in neo["nodes"]) if neo else "unavailable")
c3[1].metric("Graph relationships", sum(r["n"] for r in neo["relationships"]) if neo else "unavailable")
c3[2].metric("Gauge sites in InfluxDB", len(influx["sites"]) if influx else "unavailable")

left, right = st.columns([3, 2])
with left:
    st.markdown("### Highest-priority infrastructure (latest ranking)")
    rk, rk_err = safe("/priority-ranking/latest")
    if rk:
        ranked = [r for r in rk["results"] if r["status"] == "ranked"][:10]
        if ranked:
            df = pd.DataFrame([{"rank": r["rank"], "facility": r["name"] or r["facility_canonical_id"],
                                "type": r["facility_type"], "score": round(r["score"], 3),
                                "completeness": r["evidence_completeness"]} for r in ranked])
            st.plotly_chart(px.bar(df, x="score", y="facility", orientation="h", color="type",
                                   color_discrete_sequence=[PALETTE["primary"], PALETTE["accent"], PALETTE["water"]])
                            .update_layout(yaxis={"categoryorder": "total ascending"}, height=380,
                                           margin=dict(l=0, r=0, t=10, b=0)), use_container_width=True)
        else:
            st.info(f"Latest run ({rk['ranking_run_id']}) ranked no facility; {rk['n_withheld']} withheld for "
                    f"insufficient evidence. Warnings: {rk['warnings']}")
    elif rk_err:
        st.info(rk_err.payload.get("message"))
with right:
    st.markdown("### Dataset readiness")
    if inv:
        st.markdown("".join(f"<div>{badge(v['status'])} <b>{k}</b> <span class='ufi-muted'>{v['file_count']} file(s)</span></div>"
                            for k, v in inv["sources"].items()), unsafe_allow_html=True)
    st.markdown("### Pipeline activity")
    jobs, _ = safe("/pipeline/jobs", limit=8)
    if jobs:
        table([{"job": j["kind"], "status": j["status"], "finished": j["finished_at"], "mode": j["run_mode"]} for j in jobs])
    info, _ = safe("/system/info")
    if info:
        st.caption(f"Last successful full pipeline: {info['last_successful'].get('full_pipeline') or 'never'} · "
                   f"last integration: {info['last_successful'].get('integration') or 'never'}")
st.markdown("### Recent pipeline errors")
errs, _ = safe("/integration/errors", limit=10)
table([{k: e[k] for k in ("created_at", "stage", "source", "error_type", "message")} for e in (errs or [])])
footer()
