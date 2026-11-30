"""共用路徑、資料載入與地圖工具。"""

from __future__ import annotations

import json
from pathlib import Path

import folium
import pandas as pd
import streamlit as st
from folium.plugins import HeatMap
from shapely import wkt

ROOT = Path(__file__).resolve().parents[1]
RISK = ROOT / "risk"
FEAT = ROOT / "features"
RAW = ROOT / "raw"
CLEAN = ROOT / "clean"
ALERTS = ROOT / "alerts"
MODELS = ROOT / "models"

# 永康區預設視野（單一行政區）
YK_BOUNDS = [[22.985, 120.205], [23.075, 120.295]]
YK_CENTER = [23.03, 120.25]


@st.cache_data
def load_data():
    cards = pd.read_json(RISK / "segment_cards.json")
    segs = pd.read_parquet(FEAT / "segments.parquet")
    capture = json.loads((RISK / "capture.json").read_text(encoding="utf-8"))
    missed = json.loads((RISK / "missed_case.json").read_text(encoding="utf-8"))
    budgets = json.loads((RISK / "budget_lists.json").read_text(encoding="utf-8"))
    if "wkt" not in segs.columns:
        raise FileNotFoundError("segments missing wkt")
    segs["geometry"] = segs["wkt"].map(wkt.loads)
    segs["lat"] = segs["geometry"].map(lambda g: g.centroid.y)
    segs["lon"] = segs["geometry"].map(lambda g: g.centroid.x)
    id_col = "unit_id" if "unit_id" in segs.columns else "segment_id"
    segs["segment_id"] = segs[id_col]
    try:
        from web.data_loader import build_junction_name_map

        jmap = build_junction_name_map(segs)
    except Exception:
        jmap = {}
    segs["junction_name"] = segs["segment_id"].map(lambda s: jmap.get(str(s), ""))
    df = cards.merge(
        segs[["segment_id", "lat", "lon", "wkt", "junction_name"]],
        on="segment_id",
        how="left",
    )
    df["junction_name"] = df.get("junction_name", pd.Series(dtype=str)).fillna("")
    # HSM 文獻對照：PSI（Potential for Safety Improvement）≈ 期望 − 預測（超額風險）
    if "eb" in df.columns and "mu_nb" in df.columns:
        df["psi"] = df["eb"].astype(float) - df["mu_nb"].astype(float)
    else:
        df["psi"] = 0.0
    feat_path = FEAT / "segment_features.parquet"
    if feat_path.exists():
        full = pd.read_parquet(feat_path)
        cols = ["segment_id"] + [
            c
            for c in (
                "y_112",
                "y_113",
                "near_school",
                "degree_proxy",
                "bearing",
                "pct_rain",
                "pct_car",
                "unit_type",
                "road_class",
                "ix_density_per_km",
                "lanes",
                "oneway",
            )
            if c in full.columns
        ]
        df = df.merge(full[cols], on="segment_id", how="left", suffixes=("", "_f"))
        if "unit_type_f" in df.columns and ("unit_type" not in df.columns or df["unit_type"].isna().all()):
            df["unit_type"] = df["unit_type_f"]
    versions = {}
    if (RISK / "run_versions.json").exists():
        versions = json.loads((RISK / "run_versions.json").read_text(encoding="utf-8"))
    snap = {}
    if (FEAT / "snap_meta.json").exists():
        snap = json.loads((FEAT / "snap_meta.json").read_text(encoding="utf-8"))
    return df, capture, missed, budgets, versions, snap


# 件數色階：112＝綠、113＝藍、114＝洋紅；模型＝橙紅（預測，無純黃）
_PALETTE_112 = ("#edf8e9", "#bae4b3", "#74c476", "#31a354", "#006d2c")  # 少→多
_PALETTE_113 = ("#f1eef6", "#bdc9e1", "#74a9cf", "#2b8cbe", "#045a8d")
_PALETTE_114 = ("#f7f4f9", "#c994c7", "#df65b0", "#dd1c77", "#980043")
_PALETTE_MODEL = ("#fdd0a2", "#fd8d3c", "#f16913", "#d94801", "#7f2704")

_HEAT_GRAD_112 = {0.2: "#edf8e9", 0.4: "#bae4b3", 0.6: "#74c476", 0.8: "#31a354", 1.0: "#006d2c"}
_HEAT_GRAD_113 = {0.2: "#f1eef6", 0.4: "#bdc9e1", 0.6: "#74a9cf", 0.8: "#2b8cbe", 1.0: "#045a8d"}
_HEAT_GRAD_114 = {0.2: "#f7f4f9", 0.4: "#c994c7", 0.6: "#df65b0", 0.8: "#dd1c77", 1.0: "#980043"}
_HEAT_GRAD_MODEL = {0.2: "#fdd0a2", 0.4: "#fd8d3c", 0.6: "#f16913", 0.8: "#d94801", 1.0: "#7f2704"}


def _heat_gradient(layer: str) -> dict:
    if str(layer).startswith("112"):
        return _HEAT_GRAD_112
    if str(layer).startswith("113"):
        return _HEAT_GRAD_113
    if str(layer).startswith("114"):
        return _HEAT_GRAD_114
    return _HEAT_GRAD_MODEL


def _quantile_color(val: float, q: pd.Series, palette: tuple[str, ...]) -> str:
    """依全區分位上色（件數／風險熱力）。"""
    if val <= 0 or q is None or len(q) == 0 or float(q.max()) <= 0:
        return "#cccccc"
    breaks = [0.50, 0.75, 0.90, 0.95]
    qs = [float(q.quantile(b)) for b in breaks]
    if val >= qs[3]:
        return palette[4]
    if val >= qs[2]:
        return palette[3]
    if val >= qs[1]:
        return palette[2]
    if val >= qs[0]:
        return palette[1]
    return palette[0]


def risk_color(r_val: float, q: pd.Series, missed_id: str, sid: str, layer: str, row) -> str:
    if layer.startswith("112"):
        return _quantile_color(r_val, q, _PALETTE_112)
    if layer.startswith("113"):
        return _quantile_color(r_val, q, _PALETTE_113)
    if layer.startswith("114"):
        return _quantile_color(r_val, q, _PALETTE_114)
    # 模型預期風險（橙紅）
    if sid == missed_id:
        return "#d62728"
    base = _quantile_color(r_val, q, _PALETTE_MODEL)
    if row.get("in_model_top10") and not row.get("in_hot_top10"):
        return "#ff7f0e"
    return base


def layer_value_col(layer: str) -> str:
    """地圖圖層對應的數值欄。"""
    if layer.startswith("112"):
        return "y_112"
    if layer.startswith("113"):
        return "y_113"
    if layer.startswith("114"):
        return "y_114"
    return "r"


def layer_legend_html(layer: str) -> str:
    """左下角圖例：只隨目前圖層切換。"""
    if layer.startswith("112"):
        body = f"""
        <b>圖例｜112 年真實件數</b><br>
        <span style="color:{_PALETTE_112[4]};">■</span> 件數很高<br>
        <span style="color:{_PALETTE_112[3]};">■</span> 件數偏高<br>
        <span style="color:{_PALETTE_112[2]};">■</span> 件數中高<br>
        <span style="color:{_PALETTE_112[1]};">■</span> 件數中等<br>
        <span style="color:{_PALETTE_112[0]};">■</span> 件數較少<br>
        <small>綠色＝112 年件數（點／線）</small>
        """
    elif layer.startswith("113"):
        body = f"""
        <b>圖例｜113 年真實件數</b><br>
        <span style="color:{_PALETTE_113[4]};">■</span> 件數很高<br>
        <span style="color:{_PALETTE_113[3]};">■</span> 件數偏高<br>
        <span style="color:{_PALETTE_113[2]};">■</span> 件數中高<br>
        <span style="color:{_PALETTE_113[1]};">■</span> 件數中等<br>
        <span style="color:{_PALETTE_113[0]};">■</span> 件數較少<br>
        <small>藍色＝113 年件數（點／線）</small>
        """
    elif layer.startswith("114"):
        body = f"""
        <b>圖例｜114 年真實件數</b><br>
        <span style="color:{_PALETTE_114[4]};">■</span> 件數很高<br>
        <span style="color:{_PALETTE_114[3]};">■</span> 件數偏高<br>
        <span style="color:{_PALETTE_114[2]};">■</span> 件數中高<br>
        <span style="color:{_PALETTE_114[1]};">■</span> 件數中等<br>
        <span style="color:{_PALETTE_114[0]};">■</span> 件數較少<br>
        <small>洋紅＝114 年件數（點／線）</small>
        """
    else:
        body = f"""
        <b>圖例｜模型預期風險（112–113 預測）</b><br>
        <span style="color:#d62728;">■</span> 漏網／落差熱點<br>
        <span style="color:#ff7f0e;">■</span> 模型有・件數熱點無<br>
        <span style="color:{_PALETTE_MODEL[4]};">■</span> 風險很高<br>
        <span style="color:{_PALETTE_MODEL[3]};">■</span> 風險偏高<br>
        <span style="color:{_PALETTE_MODEL[2]};">■</span> 風險中高<br>
        <span style="color:{_PALETTE_MODEL[0]};">■</span> 其他顯示地點<br>
        <small>橙紅＝風險 r（點／線｜無光暈）</small>
        """
    return f"""
    <div id="p1-layer-legend" style="position:fixed;bottom:24px;left:24px;z-index:9999;background:white;color:#222;
    padding:8px 10px;border:1px solid #ccc;border-radius:6px;font-size:12px;max-width:220px;">
    {body}
    </div>
    """


def format_reasons(reasons) -> str:
    if isinstance(reasons, list):
        if not reasons:
            return "尚無足夠樣本可說明主因"
        return "；".join(
            f"{x.get('label', x)}（約 {x.get('pct', '')}%）" if isinstance(x, dict) else str(x)
            for x in reasons
        )
    return str(reasons)


def place_label(row) -> str:
    """地圖／清單用人讀名稱；交叉口優先顯示街道交界名。"""
    jn = ""
    try:
        jn = str(row.get("junction_name") or "").strip()
    except Exception:
        jn = ""
    if jn and jn not in {"", "nan", "None"}:
        return jn
    name = str(row.get("name") or "").strip()
    ut = str(row.get("unit_type") or "")
    if name and name not in {"", "nan", "None", "（未知名路段）"} and not name.startswith("路口_"):
        return name
    if ut == "intersection":
        return "（交叉路口）"
    if name.startswith("路口_"):
        return "（交叉路口）"
    sid = str(row.get("segment_id") or "").strip()
    return f"路段{sid}" if sid else "（路段）"


def improve_text(row) -> str:
    treat = str(row.get("treatment") or "")
    plan = str(row.get("action_plan") or "").strip()
    short = str(row.get("treatment_short") or "").strip()
    if int(row.get("sample_insufficient", 0) or 0) == 1 or "樣本不足" in treat:
        return plan or "件數偏少，建議先現場勘查，暫不建議施工項目"
    if "不建議" in treat:
        return plan or "風險雖高，但型態條件不符既有工法，建議現場勘查後再決策"
    # 優先顯示含路名的具體計畫
    body = plan if plan.startswith("計畫") else (plan or short or treat)
    delta = row.get("delta")
    try:
        d = float(delta)
        return f"{body}（依國外 CMF 模擬約可少 {d:.1f} 件，僅排序參考、非保證）"
    except Exception:
        return f"{body}（需現場勘查）"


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
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            c = geom.centroid
            return [[c.y, c.x]]
    except Exception:
        return []
    return []


def _popup_html(row) -> str:
    place = place_label(row)
    cause = format_reasons(row.get("reasons"))
    improve = improve_text(row)
    kind = "交叉路口" if str(row.get("unit_type")) == "intersection" else "路段"
    y112 = int(row.get("y_112") or 0)
    y113 = int(row.get("y_113") or 0)
    return (
        f"<b>{place}</b>（{kind}）<br>"
        f"訓練期 112 年約 {y112} 件｜113 年約 {y113} 件<br>"
        f"<b>可能原因：</b>{cause}<br>"
        f"<b>具體建議更改方案：</b>{improve}"
    )


def _focus_bounds_for_row(row) -> list | None:
    """點選後縮放用：路口小框／路段包住線段。"""
    coords = line_coords(row["wkt"]) if isinstance(row.get("wkt"), str) else []
    if len(coords) >= 2:
        lats = [c[0] for c in coords]
        lons = [c[1] for c in coords]
        pad = 0.0018
        return [[min(lats) - pad, min(lons) - pad], [max(lats) + pad, max(lons) + pad]]
    lat = row.get("lat")
    lon = row.get("lon")
    if pd.notna(lat) and pd.notna(lon):
        # 約路口尺度放大
        d = 0.0035
        return [[float(lat) - d, float(lon) - d], [float(lat) + d, float(lon) + d]]
    if len(coords) == 1:
        lat, lon = coords[0]
        d = 0.0035
        return [[lat - d, lon - d], [lat + d, lon + d]]
    return None


def build_risk_map(
    show: pd.DataFrame,
    layer: str,
    missed_id: str,
    all_r: pd.Series,
    *,
    focus_row=None,
    district_bounds: list | None = None,
    value_col: str | None = None,
) -> folium.Map:
    """預設視野＝全永康；若有 focus_row 則放大到該路口／路段。"""
    district_bounds = district_bounds or YK_BOUNDS
    vcol = value_col or layer_value_col(layer)
    if vcol not in show.columns:
        vcol = "r"
    # 分位用「目前地圖上的點」：避免 top-N 全落在全區 p95 以上→整圖同一深色
    show_q = show[vcol].fillna(0).astype(float) if vcol in show.columns else None
    if show_q is not None and len(show_q) >= 8 and float(show_q.max()) > 0:
        q = show_q
    else:
        q = all_r if all_r is not None and len(all_r) else show[vcol].fillna(0).astype(float)
    m = folium.Map(
        location=YK_CENTER,
        zoom_start=12,
        tiles="OpenStreetMap",
        max_bounds=True,
        min_zoom=11,
        max_zoom=18,
        prefer_canvas=True,
    )
    # 地圖載入中用淺灰，避免黑屏
    m.get_root().header.add_child(
        folium.Element("<style>.leaflet-container{background:#e8e8e8 !important;}</style>")
    )
    heat_pts: list[list[float]] = []
    vmax = float(q.quantile(0.95)) if len(q) else 1.0
    vmax = max(vmax, 1.0)

    for _, row in show.iterrows():
        sid = row["segment_id"]
        focused = focus_row is not None and sid == focus_row.get("segment_id")
        val = float(row[vcol]) if pd.notna(row.get(vcol)) else 0.0
        col = risk_color(val, q, missed_id, sid, layer, row)
        # 件數熱力：線寬／圓半徑隨件數放大
        if vcol.startswith("y_"):
            heat_w = 3 + min(10, val * 0.55)
            weight = 12 if focused else heat_w
            tip = f"{place_label(row)}｜{vcol.replace('y_', '')}年約 {int(val)} 件"
        else:
            weight = 9 if focused else (7 if sid == missed_id else 4)
            tip = f"{place_label(row)}｜{format_reasons(row.get('reasons'))[:40]}"
        popup = folium.Popup(_popup_html(row), max_width=320)
        coords = line_coords(row["wkt"]) if isinstance(row.get("wkt"), str) else []
        lat = row.get("lat")
        lon = row.get("lon")
        if pd.notna(lat) and pd.notna(lon) and val > 0:
            # HeatMap 權重＝件數或風險（正規化）
            heat_pts.append([float(lat), float(lon), min(1.0, val / vmax)])
        if len(coords) >= 2:
            folium.PolyLine(
                coords,
                color=col,
                weight=weight,
                opacity=0.95 if focused else 0.85,
                popup=popup,
                tooltip=tip,
            ).add_to(m)
        elif len(coords) == 1:
            rad = (6 + min(14, val * 0.6)) if vcol.startswith("y_") else (12 if focused else (8 if sid == missed_id else 6))
            folium.CircleMarker(
                coords[0],
                radius=rad if not focused else max(rad, 12),
                color=col,
                fill=True,
                fill_opacity=0.9,
                popup=popup,
                tooltip=tip,
            ).add_to(m)
        elif pd.notna(lat):
            rad = (6 + min(14, val * 0.6)) if vcol.startswith("y_") else (12 if focused else 6)
            folium.CircleMarker(
                [float(lat), float(lon)],
                radius=rad,
                color=col,
                fill=True,
                fill_opacity=0.9,
                popup=popup,
                tooltip=tip,
            ).add_to(m)

    # 只留地圖＋點／線（不疊 HeatMap 光暈）

    # 焦點：再疊一個醒目圓環
    if focus_row is not None and pd.notna(focus_row.get("lat")):
        folium.CircleMarker(
            [float(focus_row["lat"]), float(focus_row["lon"])],
            radius=18,
            color="#222",
            weight=2,
            fill=False,
            opacity=0.9,
        ).add_to(m)

    m.get_root().html.add_child(folium.Element(layer_legend_html(layer)))

    if focus_row is not None:
        fb = _focus_bounds_for_row(focus_row)
        if fb:
            m.fit_bounds(fb, padding=(28, 28))
        else:
            m.fit_bounds(district_bounds, padding=(12, 12))
    else:
        m.fit_bounds(district_bounds, padding=(12, 12))
    return m


def load_json(path: Path, default=None):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default if default is not None else {}


def _dot_color(val: float, q: pd.Series, palette: str = "actual") -> str:
    """點圖色階：actual＝洋紅（真實件數）；pred＝橙紅（預測）。"""
    if q.empty or float(q.max()) <= 0:
        return "#cccccc"
    return _quantile_color(
        val,
        q,
        _PALETTE_MODEL if palette == "pred" else _PALETTE_114,
    )


def accident_dot_map(
    show: pd.DataFrame,
    value_col: str,
    title: str,
    *,
    palette: str = "actual",
    top_n: int = 220,
) -> folium.Map:
    """件數／風險熱力圖：HeatMap＋分位上色圓點（前 top_n）。"""
    m = folium.Map(
        location=YK_CENTER,
        zoom_start=12,
        tiles="OpenStreetMap",
        max_bounds=True,
        min_zoom=11,
        max_zoom=18,
        prefer_canvas=True,
    )
    m.get_root().header.add_child(
        folium.Element("<style>.leaflet-container{background:#e8e8e8 !important;}</style>")
    )
    if value_col not in show.columns:
        m.fit_bounds(YK_BOUNDS, padding=(10, 10))
        return m
    plot = show.dropna(subset=["lat", "lon"]).nlargest(top_n, value_col)
    q = show[value_col].fillna(0).astype(float)
    vmax = float(q.quantile(0.95)) if len(q) else 1.0
    vmax = max(vmax, 1e-6)
    scale = 80.0 if value_col == "r" else 0.45
    heat_pts: list[list[float]] = []
    for _, row in plot.iterrows():
        v = float(row.get(value_col) or 0)
        if v <= 0:
            continue
        col = _dot_color(v, q, palette)
        place = place_label(row)
        if value_col == "r":
            tip = f"{place}｜預測 r={v:.3f}｜EB={float(row.get('eb') or 0):.2f}"
        elif value_col.startswith("y_"):
            tip = f"{place}｜{value_col.replace('y_', '')}年約 {int(v)} 件｜EB={float(row.get('eb') or 0):.2f}"
        else:
            tip = f"{place}｜{value_col}={v:.2f}"
        lat, lon = float(row["lat"]), float(row["lon"])
        heat_pts.append([lat, lon, min(1.0, v / vmax)])
        folium.CircleMarker(
            [lat, lon],
            radius=5 + min(14, v * scale),
            color=col,
            fill=True,
            fill_opacity=0.75,
            weight=1,
            tooltip=tip,
        ).add_to(m)

    legend = f"""
    <div style="position:fixed;bottom:18px;left:18px;z-index:9999;background:white;color:#222;
    padding:6px 8px;border:1px solid #ccc;border-radius:6px;font-size:11px;max-width:210px;">
    <b>{title}｜點／線</b><br>
    顏色越深＝數值越高<br>
    <small>無熱力光暈｜前 {top_n} 處</small>
    </div>
    """
    m.get_root().html.add_child(folium.Element(legend))
    m.fit_bounds(YK_BOUNDS, padding=(10, 10))
    return m
