"""Page 5 - InfluxDB continuous observations."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import datetime as dt

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import ApiError, get, safe
from frontend.components.ui import download_df, footer, mode_banner, page, show_error, table

page("InfluxDB — Continuous Water Observations", "USGS gauge time series . Gage height is water-surface "
     "height above a local gauge datum — it is NOT flood depth.")
mode_banner()
cat, err = safe("/influx/catalog")
if err:
    show_error(err, "InfluxDB")
    st.stop()
params, _ = safe("/water-observations/parameters")
params = params or {}
if not cat["sites"]:
    st.info("No observations in the bucket yet. Run ingestion (System Administration page).")
    st.stop()
c = st.columns(4)
sites = c[0].multiselect("Stations", cat["sites"], default=cat["sites"][:1])
parm = c[1].selectbox("Parameter", cat["parameters"],
                      format_func=lambda p: f"{p} · {params.get(p, {}).get('name', 'unmapped')} ({params.get(p, {}).get('unit', '?')})")
days = c[2].number_input("Window: last N days of record (0 = all)", value=0, min_value=0)
agg = c[3].selectbox("Aggregation", ["raw", "15m", "1h", "6h", "1d"])
fn = st.radio("Aggregate function", ["mean", "max", "min", "median"], horizontal=True) if agg != "raw" else "mean"
if params.get(parm):
    st.caption(params[parm]["description"])
summ, e = safe("/water-observations/summary", site_id=sites, parameter_code=parm)
start = None
if days and summ and summ["stats"]:
    last = max(pd.to_datetime(s["last_time"]) for s in summ["stats"])
    start = (last - pd.Timedelta(days=days)).isoformat()
try:
    res = get("/water-observations", site_id=sites, parameter_code=parm, start=start,
              window=None if agg == "raw" else agg, fn=fn, limit=200000)
    df = pd.DataFrame(res["rows"])
    st.caption(f"{res['count']:,} points · query {res['elapsed_ms']} ms")
    if not df.empty:
        unit = df["unit"].dropna().iloc[0] if df["unit"].notna().any() else params.get(parm, {}).get("unit", "")
        st.plotly_chart(px.line(df, x="time", y="value", color="site_id",
                                labels={"value": f"{params.get(parm, {}).get('name', parm)} ({unit})", "time": "UTC"}),
                        use_container_width=True)
        with st.expander("Flux query"):
            st.code(res["flux"])
        download_df(df, f"observations_{parm}.csv")
except ApiError as ex:
    show_error(ex)
st.markdown("### Statistics per station")
if summ:
    table(summ["stats"])
    st.caption(f"computed in {summ['elapsed_ms']} ms (count, mean, min, max, p50, p95, first/last time)")
st.markdown("### Missing-interval detection")
c = st.columns(3)
gsite = c[0].selectbox("Station", cat["sites"], key="gs")
interval = c[1].number_input("Expected interval (min)", value=15, min_value=1)
if c[2].button("Detect gaps"):
    try:
        g = get("/water-observations/gaps", site_id=gsite, parameter_code=parm, expected_interval_min=interval)
        st.caption(f"{g['n_points']} points · {g['gap_count']} gaps longer than 2× the expected interval")
        table(g["gaps"])
    except ApiError as ex:
        show_error(ex)
st.markdown("### Ingestion")
dq, _ = safe("/data-quality")
if dq:
    rep = next((r for r in dq["stage_reports"] if r["source"] == "usgs_timeseries"), None)
    if rep:
        st.json({"counts": rep["counts"], "duration_s": rep["duration_s"], "run_mode": rep["run_mode"],
                 "issues": rep["issues"][:10]})
footer()
