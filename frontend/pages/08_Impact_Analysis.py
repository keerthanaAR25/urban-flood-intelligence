"""Page 8 - Impact analysis per flood-evidence area."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st

from frontend.components.api import ApiError, get, safe
from frontend.components.maps import COLORS, deck, geojson_layer, to_fc
from frontend.components.ui import footer, mode_banner, page, show_error, table

page("Impact Analysis", "Flood Evidence → Exposure → Roads → Facilities → Population → Dependencies")
mode_banner()
areas, err = safe("/impact-analysis/flood-areas")
if err:
    show_error(err)
    st.stop()
if not areas:
    st.info("No flood evidence inside the study area yet. Ingest NOAA events (reported-location buffers), "
            "Sen1Floods11 extents covering Harris County, or user-supplied flood polygons, then run integration.")
    st.stop()
table(areas, height=220)
fid = st.selectbox("Select flood evidence", [a["canonical_id"] for a in areas])
try:
    d = get(f"/impact-analysis/flood-areas/{fid}")
except ApiError as e:
    show_error(e)
    st.stop()
fa = d["flood_area"]
c = st.columns(5)
c[0].metric("Evidence type", fa["extent_type"])
c[1].metric("Confidence", fa["confidence"])
c[2].metric("Roads exposed", len(d["roads"]))
c[3].metric("Facilities ≤ buffer", len(d["facilities"]))
c[4].metric("Gauge links", len(d["observations"]))
for w in d["warnings"]:
    st.warning(w)
st.caption(f"Derivation: {fa['derivation']}")
st.pydeck_chart(deck([geojson_layer(to_fc([fa], ["canonical_id", "extent_type"]), "fa", COLORS["flood"])],
                     lon=fa["geometry"]["coordinates"][0][0][0][0], lat=fa["geometry"]["coordinates"][0][0][0][1], zoom=12))
a, b = st.columns(2)
a.markdown("**Intersecting roads** (geometric exposure)"); a.dataframe(d["roads"], use_container_width=True)
b.markdown("**Nearby facilities + estimated accessibility**"); b.dataframe(d["facilities"], use_container_width=True)
st.markdown("**Population overlap**")
table(d["population"])
st.markdown("**Aligned gauge observations (environmental severity)**")
table(d["observations"])
if fa.get("event_canonical_id"):
    g, e = safe("/neo4j/flood-to-facilities", flood_area_id=fid)
    st.markdown("**Relationship paths (Neo4j)**")
    (table(g["rows"]) if g else show_error(e))
st.markdown("**Methods**")
st.json(d["methods"])
footer()
