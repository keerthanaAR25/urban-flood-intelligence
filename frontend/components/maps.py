"""pydeck map layers built only from geometries returned by the API (nothing synthesized).

Points are sized in screen PIXELS (constant size at every zoom level); a metre-based radius made a single
facility grow until it covered the whole map when zooming in. The base map uses CARTO's free light style
(needs internet; without it the data layers still render on a blank background)."""
from __future__ import annotations

import pydeck as pdk

COLORS = {"flood": [43, 108, 176, 90], "flood_low": [43, 108, 176, 40], "road": [120, 120, 120, 160],
          "road_exposed": [192, 83, 46, 230], "hospital": [180, 35, 24, 220], "shelter": [46, 125, 79, 220],
          "other": [91, 42, 60, 200], "station": [43, 108, 176, 255], "population": [183, 121, 31, 50]}
TOOLTIP = {"text": "{tooltip}", "style": {"fontSize": "12px", "backgroundColor": "#3E1F35", "color": "white"}}


def label(v, default="(unnamed)") -> str:
    return default if v in (None, "", "None") else str(v)


def geojson_layer(fc: dict, layer_id: str, fill: list[int], line: list[int] | None = None, width: int = 2,
                  pickable: bool = True) -> pdk.Layer:
    return pdk.Layer("GeoJsonLayer", fc, id=layer_id, pickable=pickable, stroked=True, filled=True,
                     get_fill_color=fill, get_line_color=line or fill, line_width_min_pixels=width,
                     line_width_max_pixels=max(width, 6))


def point_layer(rows: list[dict], layer_id: str, color: list[int] | str, radius_px: float = 6) -> pdk.Layer:
    return pdk.Layer("ScatterplotLayer", rows, id=layer_id, pickable=True, get_position="[lon, lat]",
                     get_fill_color=color, get_radius=radius_px, radius_units="'pixels'", radius_min_pixels=3, radius_max_pixels=22,
                     stroked=True, get_line_color=[255, 255, 255, 200], line_width_min_pixels=1)


def deck(layers: list[pdk.Layer], lon: float = -95.37, lat: float = 29.76, zoom: float = 9.5) -> pdk.Deck:
    return pdk.Deck(layers=layers, initial_view_state=pdk.ViewState(longitude=lon, latitude=lat, zoom=zoom),
                    map_provider="carto", map_style="light", tooltip=TOOLTIP)


def to_fc(rows: list[dict], props: list[str]) -> dict:
    feats = []
    for r in rows:
        if not r.get("geometry"):
            continue
        p = {k: r.get(k) for k in props}
        p["tooltip"] = "\n".join(f"{k}: {r.get(k)}" for k in props if r.get(k) not in (None, ""))
        feats.append({"type": "Feature", "geometry": r["geometry"], "properties": p})
    return {"type": "FeatureCollection", "features": feats}
