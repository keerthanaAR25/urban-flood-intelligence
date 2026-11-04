"""Page 3 - PostgreSQL + PostGIS module."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import streamlit as st

from frontend.components.api import ApiError, get, raw, safe
from frontend.components.maps import COLORS, deck, geojson_layer, label, point_layer, to_fc
from frontend.components.ui import download_df, footer, mode_banner, page, show_error, table

page("PostgreSQL + PostGIS", "Structured + spatial workload: integrity, joins, aggregation, spatial operations ")
mode_banner()
summ, err = safe("/postgres/summary")
if err:
    show_error(err, "PostgreSQL")
    st.stop()
k = summ["counts"]
cols = st.columns(6)
for c, key in zip(cols, ["roads", "facilities", "population_estimates", "boundaries", "flood_extents", "stations"]):
    c.metric(key.replace("_", " ").title(), f"{k[key]:,}")
tabs = st.tabs(["Roads", "Facilities", "Population", "Flood extents", "Spatial analysis", "Joins & aggregation",
                "Indexes & query plans", "Export"])
with tabs[0]:
    c = st.columns(4)
    q = c[0].text_input("Road name contains")
    mtfcc = c[1].text_input("MTFCC (e.g. S1100, S1200, S1400)")
    bbox = c[2].text_input("BBox minLon,minLat,maxLon,maxLat", "-95.45,29.70,-95.30,29.82")
    exposed = c[3].checkbox("Exposed only")
    try:
        res = get("/roads", q=q, mtfcc=mtfcc, bbox=bbox, exposed_only=exposed, limit=2000)
        st.caption(f"{res['count']} roads · {res['elapsed_ms']} ms")
        fc = to_fc(res["rows"], ["fullname", "mtfcc", "length_m", "exposed_length_m"])
        exp_fc = {"type": "FeatureCollection", "features": [f for f in fc["features"] if f["properties"].get("exposed_length_m")]}
        st.pydeck_chart(deck([geojson_layer(fc, "roads", COLORS["road"]), geojson_layer(exp_fc, "exp", COLORS["road_exposed"], width=4)],
                             zoom=11))
        df = table([{k: v for k, v in r.items() if k != "geometry"} for r in res["rows"]], height=260)
        download_df(df, "roads.csv")
    except ApiError as e:
        show_error(e)
with tabs[1]:
    c = st.columns(3)
    ft = c[0].selectbox("Type", ["", "hospital", "shelter", "shelter_unverified", "clinic", "fire_station"])
    fq = c[1].text_input("Name contains", key="fq")
    try:
        res = get("/facilities", facility_type=ft, q=fq, limit=5000)
        st.caption(f"{res['count']} facilities · {res['elapsed_ms']} ms")
        rows = [dict(r, tooltip=f"{label(r['name'])} ({r['facility_type']})") for r in res["rows"]]
        st.pydeck_chart(deck([point_layer([r for r in rows if r["facility_type"] == "hospital"], "h", COLORS["hospital"]),
                              point_layer([r for r in rows if r["facility_type"].startswith("shelter")], "s", COLORS["shelter"]),
                              point_layer([r for r in rows if r["facility_type"] not in ("hospital", "shelter", "shelter_unverified")], "o", COLORS["other"])]))
        df = table([{k: v for k, v in r.items() if k != "properties"} for r in res["rows"]], height=260)
        download_df(df, "facilities.csv")
        pick = st.selectbox("Inspect facility (original source properties)", [r["canonical_id"] for r in res["rows"]] or ["—"])
        sel = next((r for r in res["rows"] if r["canonical_id"] == pick), None)
        if sel:
            st.json(sel["properties"], expanded=False)
    except ApiError as e:
        show_error(e)
    st.markdown("**Proximity search**")
    c = st.columns(3)
    lon = c[0].number_input("Lon", value=-95.37, format="%.5f")
    lat = c[1].number_input("Lat", value=29.76, format="%.5f")
    rad = c[2].number_input("Radius (m)", value=3000, min_value=100, max_value=50000)
    if st.button("Find facilities within radius (ST_DWithin)"):
        try:
            r = get("/facilities/near", lon=lon, lat=lat, radius_m=rad)
            st.caption(f"{r['count']} results · {r['elapsed_ms']} ms")
            table(r["rows"])
        except ApiError as e:
            show_error(e)
with tabs[2]:
    try:
        res = get("/population", limit=5000)
        st.caption(f"{res['count']} ACS records · {res['elapsed_ms']} ms. Geometry comes only from TIGER boundaries "
                   "joined on GEOID; population values are never spread onto invented shapes.")
        table([{k: v for k, v in r.items() if k != "geometry"} for r in res["rows"]])
        geo = [r for r in res["rows"] if r.get("geometry")]
        if geo:
            st.pydeck_chart(deck([geojson_layer(to_fc(geo, ["name", "total_population"]), "pop", COLORS["population"])]))
        else:
            st.info("No population area has a boundary geometry loaded (TIGER tract/block-group shapefile required).")
    except ApiError as e:
        show_error(e)
with tabs[3]:
    c = st.columns(2)
    ins = c[0].selectbox("In study area", ["any", "yes", "no"])
    et = c[1].selectbox("Evidence type", ["", "sar_derived", "reported_location_buffer", "user_supplied"])
    try:
        res = get("/flood-extents", in_study_area={"any": None, "yes": True, "no": False}[ins], extent_type=et, limit=2000)
        st.caption(f"{res['count']} flood-evidence geometries · {res['elapsed_ms']} ms")
        fc = to_fc(res["rows"], ["canonical_id", "extent_type", "confidence", "area_m2"])
        if fc["features"]:
            c0 = fc["features"][0]["geometry"]["coordinates"][0][0][0]
            st.pydeck_chart(deck([geojson_layer(fc, "flood", COLORS["flood"])], lon=c0[0], lat=c0[1], zoom=10))
        table([{k: v for k, v in r.items() if k != "geometry"} for r in res["rows"]], height=260)
    except ApiError as e:
        show_error(e)
with tabs[4]:
    st.markdown("**Road–flood intersections** (geometric exposure — not passability)")
    r, e = safe("/spatial-analysis/road-intersections", limit=2000)
    (table(r["rows"], height=240) if r else show_error(e))
    st.markdown("**Population-area overlap** (area-weighted estimate, uniform density assumption)")
    r, e = safe("/spatial-analysis/population-overlap")
    (table(r["rows"]) if r else show_error(e))
    st.markdown("**Estimated accessibility** (status is always *estimated*)")
    r, e = safe("/spatial-analysis/accessibility")
    (table(r) if r is not None else show_error(e))
with tabs[5]:
    r, e = safe("/spatial-analysis/facilities-by-area")
    if r:
        st.caption(f"Join core.population_areas ⋈ facility_population_area ⋈ facilities, GROUP BY area · {r['elapsed_ms']} ms")
        table(r["rows"])
    else:
        show_error(e)
with tabs[6]:
    idx, e = safe("/postgres/indexes")
    if idx:
        df = pd.DataFrame(idx)
        df["gist"] = df["indexdef"].str.contains("USING gist")
        st.caption(f"{len(df)} indexes, {int(df['gist'].sum())} GiST spatial indexes")
        table(df.to_dict("records"), height=260)
    wl = st.selectbox("EXPLAIN ANALYZE workload", ["facility_flood_dwithin", "road_flood_intersects", "facility_bbox_lookup"])
    if st.button("Run EXPLAIN (ANALYZE, BUFFERS)"):
        try:
            p = get(f"/postgres/explain/{wl}")
            st.code(p["sql"], language="sql")
            st.json(p["plan"])
        except ApiError as e:
            show_error(e)
    sizes = summ["tables"]
    table([{"table": t["table_name"], "MB": round(t["total_bytes"] / 1e6, 3), "approx_rows": t["approx_rows"]} for t in sizes])
with tabs[7]:
    ds = st.selectbox("Dataset", ["facilities", "flood_extents", "road_exposure", "facility_exposure", "accessibility",
                                  "population_exposure"])
    fmt = st.radio("Format", ["csv", "geojson"], horizontal=True)
    if st.button("Prepare export"):
        try:
            data = raw(f"/exports/query/{ds}", fmt=fmt)
            st.download_button(f"Download {ds}.{fmt}", data, file_name=f"{ds}.{fmt}")
        except ApiError as e:
            show_error(e)
footer()
