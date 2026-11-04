"""Page 6 - Neo4j relationship graph."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from frontend.components.api import ApiError, get, safe
from frontend.components.ui import download_df, footer, mode_banner, page, show_error, table

page("Neo4j — Relationship Graph", "Flood Event → Affected Area → Road → Facility → Population. "
     "Only evidence-supported relationships; each carries derivation and confidence.")
mode_banner()
stats, err = safe("/neo4j/stats")
if err:
    show_error(err, "Neo4j")
    st.stop()
a, b, c = st.columns(3)
a.markdown("**Nodes**"); a.dataframe(pd.DataFrame(stats["nodes"]), use_container_width=True)
b.markdown("**Relationships**"); b.dataframe(pd.DataFrame(stats["relationships"]), use_container_width=True)
c.markdown("**Facility connectivity**"); c.json(stats["facility_degree"])
st.info("Facility –SERVES→ Population is intentionally absent: no service-catchment evidence exists in the supplied "
        "sources. Facility –LOCATED_IN→ PopulationArea (containment) is shown instead.")
COLORS = {"FloodArea": "#2B6CB0", "Road": "#7A7A7A", "Facility": "#B42318", "Hospital": "#B42318", "Shelter": "#2E7D4F",
          "PopulationArea": "#B7791F", "StormEvent": "#5B2A3C", "FloodEvent": "#5B2A3C", "Station": "#3182CE"}


def render(rows):
    from pyvis.network import Network
    net = Network(height="560px", width="100%", directed=True, bgcolor="#FFFFFF")
    seen = set()
    for r in rows:
        for nid, labels, name in ((r["src"], r["src_labels"], r["src_name"]), (r["dst"], r["dst_labels"], r["dst_name"])):
            if nid not in seen:
                lab = next((l for l in ("Hospital", "Shelter", "FloodEvent") if l in labels), labels[0])
                net.add_node(nid, label=str(name)[:28], title=f"{lab}\n{nid}", color=COLORS.get(lab, "#999"))
                seen.add(nid)
        net.add_edge(r["src"], r["dst"], label=r["rel"],
                     title=f"{r['rel']} conf={r.get('confidence')}\n{r.get('derivation') or ''}")
    net.toggle_physics(True)
    components.html(net.generate_html(), height=580, scrolling=False)


tabs = st.tabs(["Explore neighbourhood", "Flood → facilities", "Multi-hop traversal", "Dependency paths",
                "Multi-exposure facilities", "Consistency vs PostgreSQL"])
with tabs[0]:
    fl, _ = safe("/flood-extents", in_study_area=True, limit=500)
    opts = [r["canonical_id"] for r in (fl or {}).get("rows", [])]
    c = st.columns([3, 1, 1])
    node = c[0].text_input("Canonical id (search) — e.g. a flood area", opts[0] if opts else "")
    depth = c[1].slider("Depth", 1, 3, 2)
    lim = c[2].number_input("Max paths", 10, 1000, 150)
    if node:
        try:
            r = get("/neo4j/neighborhood", node_id=node, depth=depth, limit=lim)
            st.caption(f"{r['count']} relationships · {r['elapsed_ms']} ms (bounded traversal)")
            if r["rows"]:
                render(r["rows"])
                df = table(r["rows"], height=220)
                download_df(df, "neighbourhood.csv")
            else:
                st.info("No relationships for this node.")
        except ApiError as e:
            show_error(e)
with tabs[1]:
    fid = st.selectbox("Flood area", [""] + opts)
    try:
        r = get("/neo4j/flood-to-facilities", flood_area_id=fid or None, limit=500)
        st.caption(f"{r['count']} facility links · {r['elapsed_ms']} ms")
        table(r["rows"])
        with st.expander("Cypher"):
            st.code(r["cypher"], language="cypher")
    except ApiError as e:
        show_error(e)
with tabs[2]:
    c = st.columns([3, 1])
    sid = c[0].text_input("Start canonical id", opts[0] if opts else "", key="mh")
    d = c[1].slider("Max hops", 1, 5, 3, key="mhd")
    if sid and st.button("Traverse"):
        try:
            r = get("/neo4j/traverse", start_id=sid, depth=d, limit=300)
            st.caption(f"{r['count']} paths · {r['elapsed_ms']} ms")
            table(r["rows"])
        except ApiError as e:
            show_error(e)
with tabs[3]:
    facs, _ = safe("/facilities", limit=5000)
    fopts = [f["canonical_id"] for f in (facs or {}).get("rows", [])]
    f = st.selectbox("Facility", fopts or ["—"])
    if f and f != "—":
        try:
            r = get(f"/neo4j/dependency/{f}")
            st.caption(f"{r['elapsed_ms']} ms")
            st.json(r["rows"])
        except ApiError as e:
            show_error(e)
with tabs[4]:
    m = st.slider("Minimum flood areas + exposed access roads", 1, 10, 2)
    try:
        r = get("/neo4j/multi-exposure", min_paths=m)
        st.caption(f"{r['count']} facilities · {r['elapsed_ms']} ms")
        table(r["rows"])
    except ApiError as e:
        show_error(e)
with tabs[5]:
    r, e = safe("/neo4j/consistency")
    if r:
        df = pd.DataFrame(r)
        st.caption("Expected = evidence rows in PostGIS; observed = relationships in Neo4j. Non-zero discrepancy means an "
                   "endpoint node was missing (e.g. event without location) or a sync is stale.")
        table(df.to_dict("records"))
    else:
        show_error(e)
footer()
