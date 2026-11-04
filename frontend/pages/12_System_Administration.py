"""Page 12 - System administration (no secrets displayed)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import time

import pandas as pd
import streamlit as st

from frontend.components.api import ApiError, BASE, get, post, safe
from frontend.components.ui import badge, footer, mode_banner, page, show_error, table

page("System Administration", "Health, configuration, pipeline control, logs and job history")
mode_banner()
h, err = safe("/health")
if err:
    show_error(err); st.stop()
cols = st.columns(4)
for col, (k, v) in zip(cols, h["databases"].items()):
    col.markdown(f"**{k}** {badge(v.get('status'))}", unsafe_allow_html=True)
    col.json({kk: vv for kk, vv in v.items() if kk != "status"}, expanded=False)
if st.button("Test connections again"):
    st.rerun()
st.markdown("### Configuration (secrets redacted)")
cfg, _ = safe("/system/config")
if cfg:
    st.json(cfg)
    if not cfg["data_root_exists"]:
        st.error("DATA_ROOT does not exist. Set DATA_ROOT in .env to the folder containing your dataset folders "
                 "(e.g. C:\\Users\\you\\Downloads\\flood_data) and restart the API.")
info, _ = safe("/system/info")
if info:
    st.json(info, expanded=False)
st.markdown(f"API documentation: [{BASE}/docs]({BASE}/docs)")
st.markdown("### Pipeline execution")
stage = st.selectbox("Stage", ["full_pipeline", "initialize", "ingest_postgres", "ingest_mongodb", "ingest_influxdb",
                               "satellite", "integration", "spatial_analysis", "graph_sync", "ranking"])
confirm = st.checkbox(f"I confirm running '{stage}' (writes to the databases; all writes are idempotent upserts)")
if st.button("Run stage", disabled=not confirm, type="primary"):
    try:
        st.session_state["admin_job"] = post("/pipeline/run", json={"stage": stage, "confirm": True})["job_id"]
    except ApiError as e:
        show_error(e)
jid = st.session_state.get("admin_job")
if jid:
    j = get(f"/pipeline/jobs/{jid}")
    st.markdown(f"Job `{jid}` ({j['kind']}): {badge(j['status'])}", unsafe_allow_html=True)
    if j["status"] in ("queued", "running"):
        time.sleep(3); st.rerun()
    if j.get("result"):
        st.json(j["result"], expanded=False)
    if j.get("error"):
        st.error(j["error"][:3000])
st.markdown("### Job history")
jobs, _ = safe("/pipeline/jobs", limit=100)
table([{k: v for k, v in j.items() if k not in ("result",)} for j in (jobs or [])], height=260)
st.markdown("### Logs")
c = st.columns(2)
lvl = c[0].selectbox("Level", ["", "ERROR", "WARNING", "INFO"])
n = c[1].number_input("Lines", 50, 2000, 200)
logs, _ = safe("/system/logs", lines=n, level=lvl)
table(logs or [], height=300)
footer()
