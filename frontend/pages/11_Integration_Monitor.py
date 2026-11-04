"""Page 11 - Integration monitor."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import ApiError, get, post, safe
from frontend.components.ui import badge, footer, mode_banner, page, show_error, table

page("Integration Monitor", "Canonical IDs · spatial matching · temporal alignment · derived relationships · reconciliation")
mode_banner()
runs, err = safe("/integration/runs", limit=300)
if err:
    show_error(err); st.stop()
df = pd.DataFrame(runs)
if not df.empty:
    c = st.columns(4)
    c[0].metric("Pipeline runs recorded", len(df))
    c[1].metric("Succeeded", int((df.status == "succeeded").sum()))
    c[2].metric("Partial", int((df.status == "partial").sum()))
    c[3].metric("Failed", int((df.status == "failed").sum()))
    view = df[["started_at", "stage", "status", "run_mode", "duration_s", "message"]].copy()
    view["counts"] = df["counts"].map(lambda d: {k: v for k, v in (d or {}).items() if v})
    table(view.to_dict("records"), height=280)
    lat = df[df.duration_s.notna()]
    if not lat.empty:
        st.plotly_chart(px.box(lat, x="stage", y="duration_s", points="all", title="Stage latency (s)"), use_container_width=True)
if st.checkbox("Enable integration re-run controls"):
    steps = st.multiselect("Steps", ["sync_events", "temporal_alignment", "spatial_derivation", "graph_sync", "reconciliation"])
    if st.button("Run integration (idempotent)"):
        try:
            r = post("/integration/run", confirm=True, json=None) if not steps else                 post("/integration/run", json=steps, confirm=True)
            st.success(f"job {r['job_id']} submitted")
        except ApiError as e:
            show_error(e)
st.markdown("### Synchronization status (source → destination)")
ss, e = safe("/integration/sync-status")
(table(ss) if ss is not None else show_error(e))
st.markdown("### Reconciliation checks")
rc, e = safe("/integration/reconciliation")
if rc:
    rdf = pd.DataFrame(rc)
    rdf["state"] = rdf.apply(lambda r: "unknown (store unavailable)" if pd.isna(r["discrepancy"]) else
                             ("consistent" if r["discrepancy"] == 0 else "DISCREPANCY"), axis=1)
    table(rdf[["checked_at", "check_name", "expected", "observed", "discrepancy", "state", "sample_missing"]].to_dict("records"))
st.markdown("### Canonical ID registry")
c = st.columns(2)
et = c[0].selectbox("Entity type", ["", "road", "facility", "population_area", "station", "storm_event", "flood_area"])
q = c[1].text_input("Search id")
cr, e = safe("/integration/canonical", entity_type=et, q=q, limit=200)
if cr:
    a, b = st.columns([1, 2])
    a.dataframe(pd.DataFrame(cr["summary"]), use_container_width=True)
    with b:
        table(cr["items"], height=260)
st.markdown("### Failed records / integration errors (dead letters)")
errs, e = safe("/integration/errors", limit=500)
if errs:
    edf = pd.DataFrame(errs)
    st.plotly_chart(px.histogram(edf, x="error_type", color="stage", title="Errors by type"), use_container_width=True)
    table(edf.to_dict("records"), height=260)
else:
    st.success("No integration errors recorded.") if errs == [] else show_error(e)
footer()
