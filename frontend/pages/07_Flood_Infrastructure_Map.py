"""Page 7 - Flood and infrastructure map (only real geometries)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import streamlit as st

from frontend.components.api import safe
from frontend.components.maps import COLORS, deck, geojson_layer, label, point_layer, to_fc
from frontend.components.ui import footer, mode_banner, page, show_error

page("Flood & Infrastructure Map", "All layers come from PostGIS; no geometry is drawn unless it exists in the data.")
mode_banner()
c = st.columns(4)
bbox = c[0].text_input("Map extent filter (minLon,minLat,maxLon,maxLat)", "-95.97,29.49,-94.90,30.18")
show = {name: c[1 + i % 3].checkbox(name, value=default) for i, (name, default) in enumerate(
    [("Flood evidence", True), ("Exposed roads", True), ("All roads (bbox, ≤5000)", False), ("Hospitals", True),
     ("Shelters", True), ("Population areas", False), ("Stations", True), ("Priority scores", True)])}
layers, legend = [], []
if show["Flood evidence"]:
    fl, e = safe("/flood-extents", in_study_area=True, limit=5000)
    if fl:
        for et, col in (("sar_derived", COLORS["flood"]), ("user_supplied", COLORS["flood"]),
                        ("reported_location_buffer", COLORS["flood_low"])):
            rows = [r for r in fl["rows"] if r["extent_type"] == et]
            if rows:
                layers.append(geojson_layer(to_fc(rows, ["canonical_id", "extent_type", "confidence", "source_ref"]), et, col))
                legend.append(f"🟦 {et} ({len(rows)})")
    elif e:
        show_error(e)
if show["All roads (bbox, ≤5000)"]:
    rd, e = safe("/roads", bbox=bbox, limit=5000)
    if rd:
        layers.append(geojson_layer(to_fc(rd["rows"], ["fullname", "mtfcc"]), "roads", COLORS["road"], width=1))
if show["Exposed roads"]:
    rd, e = safe("/roads", bbox=bbox, exposed_only=True, limit=5000)
    if rd and rd["rows"]:
        layers.append(geojson_layer(to_fc(rd["rows"], ["fullname", "exposed_length_m", "length_m"]), "exposed",
                                    COLORS["road_exposed"], width=4))
        legend.append(f"🟧 geometrically exposed roads ({rd['count']})")
fac, _ = safe("/facilities", bbox=bbox, limit=5000)
rk, _ = safe("/priority-ranking/latest")
scores = {r["facility_canonical_id"]: r for r in (rk or {}).get("results", []) if r["status"] == "ranked"}
if fac:
    for ft, key in (("hospital", "Hospitals"), ("shelter", "Shelters")):
        if show[key]:
            rows = [dict(r, tooltip=f"{label(r['name'])} ({r['facility_type']})\nnearest flood evidence: "
                         + (f"{r['nearest_flood_evidence_m']:.0f} m" if r.get("nearest_flood_evidence_m") is not None else "beyond 2 km")
                         + (f"\npriority rank {scores[r['canonical_id']]['rank']}" if r["canonical_id"] in scores else ""))
                    for r in fac["rows"] if r["facility_type"].startswith(ft)]
            layers.append(point_layer(rows, ft, COLORS[ft]))
            legend.append(f"{'🔴' if ft == 'hospital' else '🟢'} {ft}s ({len(rows)})")
    if show["Priority scores"] and scores:
        pr = [dict(r, score=scores[r["canonical_id"]]["score"],
                   tooltip=f"#{scores[r['canonical_id']]['rank']} {label(r['name'])}\npriority score {scores[r['canonical_id']]['score']:.3f}")
              for r in fac["rows"] if r["canonical_id"] in scores]
        import pydeck as pdk
        layers.append(pdk.Layer("ScatterplotLayer", pr, id="priority", pickable=True, get_position="[lon, lat]",
                                get_fill_color=[192, 83, 46, 120], get_radius="6 + score * 14", radius_units="'pixels'", radius_min_pixels=3, radius_max_pixels=22,
                                stroked=True, get_line_color=[91, 42, 60], line_width_min_pixels=2))
        legend.append(f"⭕ priority (circle size ∝ score, {len(pr)})")
if show["Population areas"]:
    pop, _ = safe("/population", limit=5000)
    geo = [r for r in (pop or {}).get("rows", []) if r.get("geometry")]
    if geo:
        layers.append(geojson_layer(to_fc(geo, ["name", "total_population"]), "pop", COLORS["population"], width=1))
        legend.append(f"🟨 population areas ({len(geo)})")
    else:
        st.caption("Population areas: no boundary geometries loaded.")
if show["Stations"]:
    stn, _ = safe("/stations")
    rows = [dict(s, tooltip=f"USGS {s['site_id']} {label(s['name'], '')}") for s in (stn or {}).get("rows", []) if s.get("lon")]
    if rows:
        layers.append(point_layer(rows, "stations", COLORS["station"], radius_px=7))
        legend.append(f"🔵 gauges with coordinates ({len(rows)})")
    elif stn and stn["rows"]:
        st.caption(f"{len(stn['rows'])} stations have no coordinates in the supplied metadata and are not placed on the map.")
st.markdown(" · ".join(legend) or "No layers with data.")
b = [float(x) for x in bbox.split(",")]
st.pydeck_chart(deck(layers, lon=(b[0] + b[2]) / 2, lat=(b[1] + b[3]) / 2, zoom=9.3), height=640)
footer()
