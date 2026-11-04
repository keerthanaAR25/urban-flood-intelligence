"""Page 4 - MongoDB flood-event documents."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import datetime as dt

import pandas as pd
import plotly.express as px
import streamlit as st

from frontend.components.api import ApiError, get, safe
from frontend.components.ui import PALETTE, download_df, footer, mode_banner, page, show_error, table

page("MongoDB — Flood-Event Documents", "Flexible, semi-structured NOAA Storm Events")
mode_banner()
stats, err = safe("/mongo/stats")
if err:
    show_error(err, "MongoDB")
    st.stop()
agg = stats["aggregates"]
c = st.columns(4)
c[0].metric("Documents", f"{agg['total']:,}")
c[1].metric("Event types", len(agg["by_type"]))
c[2].metric("Storage (MB)", round((stats["collection"].get("storage_bytes") or 0) / 1e6, 2))
c[3].metric("Aggregation time (ms)", agg["elapsed_ms"])
st.markdown("### Search")
types = [t["_id"] for t in agg["by_type"] if t["_id"]]
c = st.columns(4)
etype = c[0].selectbox("Event type", [""] + types)
start = c[1].date_input("From", value=None)
end = c[2].date_input("To", value=None)
text = c[3].text_input("Narrative text search")
c = st.columns(4)
county = c[0].text_input("County / zone name")
min_damage = c[1].number_input("Min property damage (USD)", value=0.0, min_value=0.0)
has_loc = c[2].selectbox("Has coordinates", ["any", "yes", "no"])
page_no = c[3].number_input("Page", min_value=1, value=1)
try:
    res = get("/flood-events", event_type=etype, text=text, county=county,
              start=dt.datetime.combine(start, dt.time()).isoformat() + "Z" if start else None,
              end=dt.datetime.combine(end, dt.time(23, 59)).isoformat() + "Z" if end else None,
              min_damage=min_damage or None, has_location={"any": None, "yes": True, "no": False}[has_loc],
              limit=100, offset=(page_no - 1) * 100)
    st.caption(f"{res['total']:,} matching · showing {res['count']} · {res['elapsed_ms']} ms · filter {res['query']}")
    df = pd.DataFrame([{"_id": d["_id"], "type": d.get("event_type"), "begin_utc": d.get("begin_time_utc"),
                        "county/zone": d.get("cz_name"), "damage_usd": d.get("damage_property_usd"),
                        "deaths": d.get("deaths"), "narrative": (d.get("event_narrative") or "")[:160]} for d in res["items"]])
    table(df.to_dict("records"), height=300)
    download_df(df, "flood_events_filtered.csv")
    pick = st.selectbox("Inspect document", [""] + [d["_id"] for d in res["items"]])
    if pick:
        doc = get(f"/flood-events/{pick}")
        a, b = st.columns(2)
        a.markdown("**Normalized fields**")
        a.json({k: v for k, v in doc.items() if k != "raw"}, expanded=False)
        b.markdown("**Raw source fields (as in NOAA file)**")
        b.json(doc.get("raw"), expanded=False)
except ApiError as e:
    show_error(e)
st.markdown("### Aggregations")
bt = pd.DataFrame(agg["by_type"]).rename(columns={"_id": "event_type"})
if not bt.empty:
    a, b = st.columns(2)
    a.plotly_chart(px.bar(bt, x="event_type", y="n", title="Events by type", color_discrete_sequence=[PALETTE["primary"]]),
                   use_container_width=True)
    b.plotly_chart(px.bar(bt, x="event_type", y="damage_usd", title="Reported property damage (USD; unknown excluded)",
                          hover_data=["damage_known"], color_discrete_sequence=[PALETTE["accent"]]), use_container_width=True)
bm = pd.DataFrame(agg["by_month"])
if not bm.empty:
    bm["month_start"] = pd.to_datetime(dict(year=bm.year, month=bm.month, day=1))
    st.plotly_chart(px.line(bm, x="month_start", y="n", color="event_type", markers=True, title="Temporal trend"),
                    use_container_width=True)
q, e = safe("/mongo/quality")
if q:
    st.markdown("### Data quality")
    st.json(q, expanded=False)
st.markdown("### Indexes")
table([{"name": k, "key": str(v.get("key")), "unique": v.get("unique", False)} for k, v in stats["indexes"].items()])
footer()
