"""匯出離線 Folium HTML（submit/demo_map.html），方便錄影或無 Streamlit 時展示。"""

from __future__ import annotations

import json
from pathlib import Path

import folium
import pandas as pd
from shapely import wkt

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "submit" / "demo_map.html"


def line_coords(wkt_str: str):
    try:
        geom = wkt.loads(wkt_str)
        if geom.geom_type == "LineString":
            return [[y, x] for x, y in geom.coords]
        if geom.geom_type == "MultiLineString":
            coords = []
            for part in geom.geoms:
                coords.extend([[y, x] for x, y in part.coords])
            return coords
    except Exception:
        return []
    return []


def main():
    cards = pd.read_json(ROOT / "risk" / "segment_cards.json")
    segs = pd.read_parquet(ROOT / "features" / "segments.parquet")
    missed = json.loads((ROOT / "risk" / "missed_case.json").read_text(encoding="utf-8"))
    capture = json.loads((ROOT / "risk" / "capture.json").read_text(encoding="utf-8"))
    df = cards.merge(segs[["segment_id", "wkt"]], on="segment_id", how="left")
    show = df[df["in_model_top10"] | df["in_hot_top10"] | (df["segment_id"] == missed["segment_id"])]

    m = folium.Map(location=[23.03, 120.25], zoom_start=13, tiles="OpenStreetMap")
    bounds = []
    for _, row in show.iterrows():
        if row["segment_id"] == missed["segment_id"]:
            col, weight = "#d62728", 7
        elif row["in_model_top10"] and not row["in_hot_top10"]:
            col, weight = "#ff7f0e", 5
        elif row["in_model_top10"]:
            col, weight = "#e6550d", 4
        elif row["in_hot_top10"]:
            col, weight = "#3182bd", 4
        else:
            col, weight = "#9ecae1", 3
        coords = line_coords(row["wkt"]) if isinstance(row.get("wkt"), str) else []
        if len(coords) < 2:
            continue
        folium.PolyLine(
            coords,
            color=col,
            weight=weight,
            opacity=0.9,
            popup=f"{row['segment_id']} {row['name']}<br>EB={row['eb']:.2f} y114={row['y_114']}",
        ).add_to(m)
        bounds.extend(coords)
    if bounds:
        m.fit_bounds(bounds, padding=(20, 20))

    title = (
        f"永康風險路段｜Capture 模型 {capture['Capture_model_10pct']:.1%}／"
        f"熱點 {capture['Capture_hotspot113_10pct']:.1%}｜"
        f"漏網 {missed.get('name')} {missed['segment_id']}"
    )
    m.get_root().html.add_child(
        folium.Element(
            f"<div style='position:fixed;top:10px;left:50px;z-index:9999;background:white;"
            f"padding:8px 12px;border:1px solid #ccc;border-radius:6px;font-size:13px;'>{title}</div>"
        )
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    m.save(str(OUT))
    print("wrote", OUT, "segments", len(show))


if __name__ == "__main__":
    main()
