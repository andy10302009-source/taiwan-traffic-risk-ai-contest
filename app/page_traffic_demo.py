"""版面 2：永康全路網假車流（塞車調速・風向流動）＋點擊道路資訊／改動＋回測。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import folium
import numpy as np
import pandas as pd
import streamlit as st
from folium.plugins import AntPath
from streamlit_folium import st_folium

from app.common import (
    RISK,
    YK_BOUNDS,
    build_risk_map,
    format_reasons,
    improve_text,
    line_coords,
    place_label,
)

# 永康區大致範圍（單一行政區）
YK_BOUNDS = [[22.985, 120.205], [23.075, 120.295]]
YK_CENTER = [23.03, 120.25]


def fake_flow(df: pd.DataFrame) -> pd.Series:
    """合成相對流量指數：q ∝ (1+r)×√length，正規化 0–1。非實測車流。"""
    r = df["r"].fillna(0).astype(float).clip(lower=0)
    L = np.sqrt(df["length_m"].fillna(1).astype(float).clip(lower=1))
    q = (1.0 + r) * L
    q = (q - q.min()) / max(float(q.max() - q.min()), 1e-9)
    return q


def fake_congestion(df: pd.DataFrame, q: pd.Series | None = None) -> pd.Series:
    """合成塞車指數 0–1：低速＋高流量＋高風險 → 較塞。非實測。"""
    speed = df["speed_median"] if "speed_median" in df.columns else pd.Series(40.0, index=df.index)
    speed = speed.fillna(40).astype(float).clip(8, 90)
    r = df["r"].fillna(0).astype(float).clip(lower=0)
    if q is None:
        q = fake_flow(df)
    r95 = float(r.quantile(0.95)) if len(r) else 1.0
    r_n = (r / max(r95, 1e-9)).clip(0, 1)
    slow = 1.0 - (speed - 8) / 82.0  # 越慢越塞
    jam = 0.40 * slow + 0.35 * q.astype(float) + 0.25 * r_n
    return jam.clip(0, 1)


def cong_label(j: float) -> str:
    if j < 0.33:
        return "順暢"
    if j < 0.66:
        return "緩行"
    return "壅塞"


def apply_cmf_after(df: pd.DataFrame, selected: set[str]) -> pd.DataFrame:
    """施工前後假車流（與 web.data_loader.apply_cmf_after 對齊：前後差異要明顯）。"""
    out = df.copy()
    out["eb_after"] = out["eb"].astype(float)
    out["delta_sim"] = 0.0
    out["changed"] = False
    out["change_note"] = ""
    if "cost" not in out.columns:
        out["cost"] = 0
    mask = (
        out["segment_id"].isin(selected)
        & out["recommend"].fillna(False).astype(bool)
        & (out["cost"].fillna(0) > 0)
    )
    for i, row in out[mask].iterrows():
        cmf = row.get("cmf")
        p = float(row.get("p") or 0)
        eb = float(row["eb"])
        if cmf is None or (isinstance(cmf, float) and np.isnan(cmf)):
            mu2 = float(row.get("mu_after", eb) or eb)
        else:
            mu2 = eb * (1 - p + p * float(cmf))
        out.at[i, "eb_after"] = mu2
        out.at[i, "delta_sim"] = eb - mu2
        out.at[i, "changed"] = True
        treat = str(row.get("treatment_short") or row.get("treatment") or "改善工法")
        plan = str(row.get("action_plan") or "")[:60]
        out.at[i, "change_note"] = (
            f"施工模擬：{treat}"
            + (f"；{plan}" if plan else "")
            + f"；EB {eb:.2f}→{mu2:.2f}（約少 {eb - mu2:.2f} 件）"
        )

    out["r_after"] = out["eb_after"] / out["length_m"].clip(lower=1)
    r_before = out["eb"].astype(float) / out["length_m"].clip(lower=1)  # 每公尺風險，非每處件數
    out["q_before"] = fake_flow(out.assign(r=r_before))
    out["q_after"] = fake_flow(out.assign(r=out["r_after"]))
    out["cong_before"] = fake_congestion(out.assign(r=r_before), out["q_before"])
    cong_a = out["cong_before"].astype(float).copy()
    q_a = out["q_after"].astype(float).copy()

    # 1) 已選＋有工法：大幅紓解
    for i, row in out[out["changed"]].iterrows():
        eb = max(float(row["eb"]), 0.05)
        relief = 0.28 + 0.52 * min(1.0, float(row["delta_sim"]) / eb)
        cong_a.at[i] = float(row["cong_before"]) * (1.0 - relief)
        q_a.at[i] = float(row["q_after"]) * (1.0 - 0.55 * relief)
        note = str(row["change_note"])
        out.at[i, "change_note"] = (
            f"{note}；塞車 {cong_label(float(row['cong_before']))}"
            f"→{cong_label(cong_a.at[i])}（指數 {float(row['cong_before']):.2f}→{cong_a.at[i]:.2f}）"
        )

    # 2) 其餘已選點：施工區管理效應
    sel_mask = out["segment_id"].isin(selected) & ~out["changed"].astype(bool)
    if sel_mask.any():
        cong_a.loc[sel_mask] = (cong_a.loc[sel_mask] * 0.72).clip(0, 1)
        q_a.loc[sel_mask] = (q_a.loc[sel_mask] * 0.82).clip(lower=0)

    # 3) 高壅塞外溢
    spill = (~out["changed"].astype(bool)) & (cong_a > 0.40)
    if spill.any():
        factor = (1.0 - (0.10 + 0.12 * cong_a.loc[spill].clip(0, 1))).clip(0.75, 0.95)
        cong_a.loc[spill] = (cong_a.loc[spill] * factor).clip(0, 1)
        q_a.loc[spill] = (q_a.loc[spill] * 0.92).clip(lower=0)

    # 4) 空間外溢（靠近改動點）
    if out["changed"].any() and {"lat", "lon"}.issubset(out.columns):
        ch = out.loc[out["changed"], ["lat", "lon"]].dropna()
        if len(ch):
            clat = ch["lat"].to_numpy(dtype=float)
            clon = ch["lon"].to_numpy(dtype=float)
            for i, row in out.loc[~out["changed"].astype(bool)].iterrows():
                if pd.isna(row.get("lat")) or pd.isna(row.get("lon")):
                    continue
                d2 = (clat - float(row["lat"])) ** 2 + (clon - float(row["lon"])) ** 2
                if len(d2) and float(np.min(d2)) < (0.012**2):
                    cong_a.at[i] = float(cong_a.at[i]) * 0.80
                    q_a.at[i] = float(q_a.at[i]) * 0.88

    out["q_after"] = q_a.clip(lower=0)
    out["cong_after"] = cong_a.clip(0, 1)
    return out


def _cong_color(jam: float, selected: bool) -> str:
    if selected:
        return "#2ca02c"
    if jam < 0.33:
        return "#74c476"
    if jam < 0.66:
        return "#fdae6b"
    return "#e31a1c"


def _latlon_to_lonlat(coords: list) -> list:
    return [[c[1], c[0]] for c in coords]


def _road_popup_html(row, *, cong_col: str, flow_col: str, selected: set[str]) -> str:
    place = place_label(row)
    kind = "交叉路口" if str(row.get("unit_type")) == "intersection" else "路段"
    jam = float(row[cong_col])
    flow = float(row[flow_col])
    speed = float(row.get("speed_median") or 0)
    cause = format_reasons(row.get("reasons"))
    sel = row["segment_id"] in selected
    changed = bool(row.get("changed"))
    lines = [
        f"<b>{place}</b>（{kind}）",
        f"塞車：<b>{cong_label(jam)}</b>（指數 {jam:.2f}）",
        f"合成流量：{flow:.2f}",
        f"速限／中位速示意：{speed:.0f}" if speed else "速限：—",
        f"近一年事故約 {int(row.get('y_114') or 0)} 件｜單位風險 r={float(row.get('r') or 0):.3f}",
        f"可能原因：{cause}",
    ]
    if sel or changed:
        lines.append("<hr style='margin:6px 0'>")
        lines.append("<b>這條路改了什麼？</b>")
        if changed and row.get("change_note"):
            lines.append(str(row["change_note"]))
        else:
            lines.append("已列入建設選集，但條件不足未套 CMF。")
        lines.append(improve_text(row))
        if row.get("cmf") is not None and not (isinstance(row.get("cmf"), float) and np.isnan(row.get("cmf"))):
            lines.append(f"CMF={float(row['cmf']):.2f}（國外係數，示意）")
    else:
        lines.append("<hr style='margin:6px 0'>")
        lines.append("尚未納入本次施工模擬。")
        lines.append(improve_text(row))
    return "<br>".join(lines)


def flow_map(
    df: pd.DataFrame,
    flow_col: str,
    cong_col: str,
    title: str,
    selected: set[str],
    *,
    animate_top: int = 70,
    phase: str | None = None,
) -> folium.Map:
    """永康路網＋塞車著色＋風向流動；施工前後流動速度不同。"""
    phase_key = phase or ("after" if "after" in str(cong_col) else "before")
    is_after = phase_key == "after"
    # 施工後：流動較快（delay 較小）；施工前較慢
    delay_scale = 0.62 if is_after else 1.15
    weight_mul = 0.85 if is_after else 1.10
    m = folium.Map(
        location=YK_CENTER,
        zoom_start=13,
        tiles="OpenStreetMap",
        max_bounds=True,
        min_zoom=12,
        max_zoom=17,
        prefer_canvas=True,
    )
    m.get_root().header.add_child(
        folium.Element("<style>.leaflet-container{background:#e8e8e8 !important;}</style>")
    )
    m.fit_bounds(YK_BOUNDS, padding=(8, 8))

    roads = df[df["wkt"].notna()].copy()
    if "unit_type" in roads.columns:
        segs = roads[roads["unit_type"] != "intersection"].copy()
        ixs = roads[roads["unit_type"] == "intersection"].copy()
    else:
        segs, ixs = roads, roads.iloc[0:0]

    # 動畫優先：壅塞高＋已施工
    rank = segs[cong_col].astype(float) * 0.7 + segs[flow_col].astype(float) * 0.3
    segs = segs.assign(_rank=rank)
    animate_ids = set(segs.nlargest(animate_top, "_rank")["segment_id"]) | selected

    features = []
    anim_rows: list[tuple] = []
    for _, row in segs.iterrows():
        coords = line_coords(row["wkt"]) if isinstance(row.get("wkt"), str) else []
        if len(coords) < 2:
            continue
        sid = row["segment_id"]
        jam = float(row[cong_col])
        flow = float(row[flow_col])
        sel = sid in selected
        color = _cong_color(jam, sel)
        weight = max(1, int((2 + int(4 * jam)) * weight_mul))
        place = place_label(row)
        popup_html = _road_popup_html(row, cong_col=cong_col, flow_col=flow_col, selected=selected)
        change_txt = (
            str(row.get("change_note") or "")[:120]
            if bool(row.get("changed"))
            else ("已列入建設選集" if sel else "尚未施工模擬")
        )
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "LineString", "coordinates": _latlon_to_lonlat(coords)},
                "properties": {
                    "color": color,
                    "weight": weight,
                    "opacity": 0.40 if sid in animate_ids else 0.70,
                    "place": place,
                    "cong": cong_label(jam),
                    "jam": round(jam, 2),
                    "flow": round(flow, 2),
                    "y114": int(row.get("y_114") or 0),
                    "cause": format_reasons(row.get("reasons"))[:80],
                    "changed": change_txt,
                    "segment_id": str(sid),
                },
            }
        )
        if sid in animate_ids:
            # 塞得越嚴重，流動越慢；施工後整體加快
            delay = int((3200 + 5800 * jam) * delay_scale)
            anim_rows.append((coords, color, weight, delay, popup_html, place))

    gj = folium.GeoJson(
        {"type": "FeatureCollection", "features": features},
        name="永康路網",
        style_function=lambda f: {
            "color": f["properties"]["color"],
            "weight": f["properties"]["weight"],
            "opacity": f["properties"]["opacity"],
        },
        tooltip=folium.GeoJsonTooltip(
            fields=["place", "cong", "jam", "flow", "changed"],
            aliases=["道路", "塞車", "塞車指數", "合成流量", "改動"],
            sticky=True,
        ),
        popup=folium.GeoJsonPopup(
            fields=["place", "cong", "jam", "flow", "y114", "cause", "changed"],
            aliases=["道路", "塞車", "塞車指數", "合成流量", "近一年件數", "可能原因", "改了什麼"],
            max_width=360,
        ),
    )
    gj.add_to(m)

    # 風向式慢流動（dash 拉長、delay 拉大）
    for coords, color, weight, delay, popup_html, place in anim_rows:
        AntPath(
            locations=coords,
            color=color,
            weight=max(2, weight),
            opacity=0.85,
            delay=delay,
            dash_array=[22, 48],
            pulse_color="#f7f7f7",
            hardwareAccelerated=True,
            popup=folium.Popup(popup_html, max_width=340),
            tooltip=place,
        ).add_to(m)

    ix_show = ixs.nlargest(min(120, len(ixs)), cong_col) if len(ixs) else ixs
    for _, row in ix_show.iterrows():
        if pd.isna(row.get("lat")):
            continue
        jam = float(row[cong_col])
        folium.CircleMarker(
            [float(row["lat"]), float(row["lon"])],
            radius=3 + int(4 * jam),
            color=_cong_color(jam, row["segment_id"] in selected),
            fill=True,
            fill_opacity=0.8,
            popup=folium.Popup(
                _road_popup_html(row, cong_col=cong_col, flow_col=flow_col, selected=selected),
                max_width=340,
            ),
            tooltip=place_label(row),
        ).add_to(m)

    legend = f"""
    <div style="position:fixed;top:12px;left:56px;z-index:9999;background:white;color:#222;
    padding:8px 10px;border:1px solid #ccc;border-radius:6px;font-size:12px;max-width:280px;">
    <b>{title}</b><br>
    範圍：僅<strong>臺南市永康區</strong><br>
    <span style="color:#74c476;">■</span> 順暢　
    <span style="color:#fdae6b;">■</span> 緩行　
    <span style="color:#e31a1c;">■</span> 壅塞<br>
    <span style="color:#2ca02c;">■</span> 已選建設（施工模擬）<br>
    <small>虛線＝慢速風向流動（塞越嚴重越慢）｜點線看道路／改動</small>
    </div>
    """
    m.get_root().html.add_child(folium.Element(legend))
    m.fit_bounds(YK_BOUNDS, padding=(12, 12))
    return m


def _nearest_segment(df: pd.DataFrame, lat: float, lon: float):
    if df.empty or "lat" not in df.columns:
        return None
    d = (df["lat"].astype(float) - lat) ** 2 + (df["lon"].astype(float) - lon) ** 2
    return df.loc[d.idxmin()]


def _show_road_card(row, *, cong_col: str, flow_col: str, selected: set[str]):
    st.markdown(f"### 道路資訊｜{place_label(row)}")
    jam = float(row[cong_col])
    a, b, c, d = st.columns(4)
    a.metric("塞車", cong_label(jam))
    b.metric("塞車指數", f"{jam:.2f}")
    c.metric("合成流量", f"{float(row[flow_col]):.2f}")
    d.metric("近一年件數", int(row.get("y_114") or 0))
    st.write(f"**可能原因**：{format_reasons(row.get('reasons'))}")
    st.write(f"**改善建議**：{improve_text(row)}")
    if bool(row.get("changed")) or row["segment_id"] in selected:
        st.success("**改了那些東西**")
        if row.get("change_note"):
            st.write(row["change_note"])
        else:
            st.write("已列入建設選集。")
        short = row.get("treatment_short") or str(row.get("treatment") or "").split("｜")[0]
        if short:
            st.write(f"工法類型：{short}｜成本等級：{row.get('cost_level', '—')}")
        if row.get("action_plan"):
            st.write(f"具體計畫：{row['action_plan']}")
        st.caption(str(row.get("cmf_disclaimer") or "依國外 CMF 模擬，僅排序參考。"))
    else:
        st.info("此路段尚未納入本次施工模擬（地圖上非綠線）。")


def render_backtest_proof(df: pd.DataFrame, capture: dict, missed=None) -> None:
    """頁面最下方：與版面①同一套熱力圖樣——左預測、右 114 真實。"""
    st.divider()
    st.subheader("回測證明｜112–113 預測 × 114 真實事故")
    st.caption(
        "圖樣與版面①相同（路段上色＋熱力＋左下圖例）。"
        "左＝模型預期風險（只用 112–113）；右＝114 真實件數（答案年）。"
    )
    missed_id = (missed or {}).get("segment_id") or ""

    # 左：同①「模型預期風險」
    show_pred = df[df["in_model_top10"].fillna(False) | df["in_hot_top10"].fillna(False)].copy()
    if "sample_insufficient" in show_pred.columns:
        show_pred = show_pred[show_pred["sample_insufficient"].fillna(0).astype(int) == 0]
    if show_pred.empty:
        show_pred = df.nlargest(200, "r")

    # 右：同①年分件數熱力，改用 114
    if "y_114" in df.columns:
        base114 = df[df["y_114"].fillna(0).astype(float) > 0]
        show_114 = base114.nlargest(min(400, len(base114)), "y_114") if not base114.empty else df.nlargest(200, "r")
    else:
        show_114 = df.nlargest(200, "r")

    left, right = st.columns(2)
    with left:
        st.markdown("**左：112–113 模型預測（同版面①・橙紅）**")
        with st.spinner("繪製預測熱力圖…"):
            m_pred = build_risk_map(
                show_pred,
                "模型預期風險",
                missed_id,
                df["r"],
                district_bounds=YK_BOUNDS,
                value_col="r",
            )
        st_folium(
            m_pred,
            height=480,
            width=None,
            use_container_width=True,
            key="p2_proof_pred_v2",
            returned_objects=[],
        )
        st.caption("橙紅＝單位風險 r；特徵未用 114。")
    with right:
        st.markdown("**右：114 年真實件數（同①年分熱力・洋紅）**")
        with st.spinner("繪製 114 件數熱力圖…"):
            m_act = build_risk_map(
                show_114,
                "114 年件數（真實）",
                missed_id,
                df["y_114"] if "y_114" in df.columns else df["r"],
                district_bounds=YK_BOUNDS,
                value_col="y_114" if "y_114" in df.columns else "r",
            )
        st_folium(
            m_act,
            height=480,
            width=None,
            use_container_width=True,
            key="p2_proof_actual_v2",
            returned_objects=[],
        )
        st.caption(
            f"洋紅＝114 實際件數"
            + (f"（全區約 {int(df['y_114'].fillna(0).sum())} 件）" if "y_114" in df.columns else "")
            + "；對照左圖熱區是否重疊。"
        )

    st.markdown("**Capture 曲線（各排序取前 k%，能抓住多少「114 真實事故」）**")
    st.caption(
        "**114 不是曲線之一**：它是每條線共同的答案（被抓住的件數）。"
        "若用 114 自己排序再評 114，等於偷看答案，不公平。"
    )

    def _cap_from_score(score: pd.Series, y: pd.Series, pct: float) -> float:
        n = max(1, int(np.ceil(pct * len(score))))
        idx = score.fillna(0).nlargest(n).index
        return float(y.loc[idx].sum() / max(float(y.sum()), 1.0))

    # 112／113 熱點：有欄位就現場算；否則退回 capture.json
    L = df["length_m"].fillna(1).astype(float).clip(lower=1) if "length_m" in df.columns else 1.0
    y114 = df["y_114"].fillna(0).astype(float) if "y_114" in df.columns else None
    cap_rows = []
    for pct in (10, 20, 30):
        key = f"{pct}pct"
        p = pct / 100.0
        c_model = float(capture.get(f"Capture_model_{key}", 0))
        c_h113 = float(capture.get(f"Capture_hotspot113_{key}", 0))
        c_rand = float(capture.get(f"Capture_random_{key}_mean", 0))
        if y114 is not None and "y_112" in df.columns:
            c_h112 = _cap_from_score(df["y_112"].fillna(0).astype(float) / L, y114, p)
        else:
            c_h112 = float(capture.get(f"Capture_hotspot112_{key}", 0))
        if y114 is not None and "y_113" in df.columns:
            c_h113 = _cap_from_score(df["y_113"].fillna(0).astype(float) / L, y114, p)
        cap_rows.append(
            {
                "前 k%": pct,
                "預測模型（EB）": c_model * 100,
                "112 熱點": c_h112 * 100,
                "113 熱點": c_h113 * 100,
                "隨機基準": c_rand * 100,
            }
        )
    st.line_chart(pd.DataFrame(cap_rows).set_index("前 k%"), height=260)
    row10 = cap_rows[0]
    st.caption(
        f"@10%：模型 **{row10['預測模型（EB）']:.1f}%**　｜　"
        f"112 熱點 {row10['112 熱點']:.1f}%　｜　"
        f"113 熱點 {row10['113 熱點']:.1f}%　｜　"
        f"隨機 {row10['隨機基準']:.1f}%　"
        "→ 四條都在比「能抓到多少 114」；模型應高於隨機。"
    )

    st.markdown("**前 10% 高風險單元：預測 EB vs 114 真實件數**")
    top = df.nlargest(max(1, int(len(df) * 0.10)), "r").copy()
    scatter = pd.DataFrame(
        {
            "預測 EB（112–113）": top["eb"].astype(float).clip(upper=40),
            "114 真實件數": top["y_114"].astype(float).clip(upper=40),
        }
    )
    st.scatter_chart(scatter, x="預測 EB（112–113）", y="114 真實件數", height=280)
    hit = int((top["y_114"].fillna(0) > 0).sum())
    st.caption(
        f"前 10% 共 {len(top)} 處；其中 **{hit}** 處在 114 年確實有事故 "
        f"（{hit / max(len(top), 1):.0%}）。點越靠右上＝預測高且真實也高。"
    )

    st.markdown("**模型風險 Top 15｜預測 ↔ 真實對照**")
    top15 = df.nlargest(15, "r").copy()
    y_train_col = (
        top15["y_train"].astype(int)
        if "y_train" in top15.columns
        else pd.Series(0, index=top15.index)
    )
    proof_tbl = pd.DataFrame(
        {
            "地點": top15.apply(place_label, axis=1),
            "預測 EB": top15["eb"].astype(float).round(2),
            "預測 r": top15["r"].astype(float).round(3),
            "訓練期件數(112–113)": y_train_col,
            "114 真實件數": top15["y_114"].astype(int),
            "有對上": top15["y_114"].fillna(0).astype(int).map(lambda x: "✓" if x > 0 else "—"),
        }
    )
    st.dataframe(proof_tbl, use_container_width=True, hide_index=True)
    st.caption(
        "Capture 不是分類準確率，而是「優先看這些地點能涵蓋多少實際事故」。"
        "CMF 施工模擬≠本地保證減量。"
    )


def render_backtest_sidebar(capture, missed, snap, versions=None):
    """版面②左側：回測數據＋做法說明。"""
    st.sidebar.markdown("## 回測數據（112–113→114）")
    with st.sidebar.expander("回測怎麼算", expanded=True):
        st.markdown(
            """
**時間驗證（非隨機切分）**

- 特徵／訓練：**112–113**  
- 答案 y：**114** 傷亡件數  
- 主排序：**NB＋EB**，r＝EB／L（對齊 HSM）  
- **PSI**=EB−μ：超額風險對照  
- **Capture@k**：取前 k% 單元，算抓住多少 114 事故  
- 對照：113 熱點、純模型、隨機基準  
- 本頁施工前後＝**CMF 模擬**，不重訓模型  
- 學習筆記：`docs/學習筆記_網路上工具與方法.md`  
"""
        )
    with st.sidebar.expander("假車流／塞車做法", expanded=False):
        st.markdown(
            """
- 流量 q ∝ (1＋r)×√路長  
- 塞車：低速＋高流量＋高風險  
- 流動像風：塞越嚴重越慢  
- 施工後：EB↓、塞車明顯下降（CMF＋外溢紓解；流動較快）  
"""
        )

    st.sidebar.markdown("### Capture 回測數字")
    st.sidebar.metric("Capture@10% 模型", f"{capture.get('Capture_model_10pct', 0):.1%}")
    st.sidebar.metric("Capture@10% 熱點", f"{capture.get('Capture_hotspot113_10pct', 0):.1%}")
    st.sidebar.metric("隨機基準@10%", f"{capture.get('Capture_random_10pct_mean', 0):.1%}")
    st.sidebar.metric("路長覆蓋@10%", f"{capture.get('length_coverage_model_10pct', 0):.1%}")
    st.sidebar.caption(
        f"@20% {capture.get('Capture_model_20pct', 0):.1%}｜"
        f"@30% {capture.get('Capture_model_30pct', 0):.1%}"
    )
    st.sidebar.caption(
        f"純模型@10% {capture.get('Capture_pure_model_10pct', 0):.1%}｜"
        f"純歷史@10% {capture.get('Capture_pure_history_10pct', 0):.1%}"
    )
    st.sidebar.caption(f"漏網：{place_label(missed)}")
    if snap:
        st.sidebar.caption(f"吸附 {snap.get('snap_rate', 0):.1%}")
    if (RISK / "sensitivity.json").exists():
        try:
            sens = json.loads((RISK / "sensitivity.json").read_text(encoding="utf-8"))
            at = sens.get("at_10pct", {})
            with st.sidebar.expander("敏感度@10%", expanded=False):
                st.write(
                    {
                        "EB": at.get("EB_r"),
                        "熱點113": at.get("hotspot_113"),
                        "純模型": at.get("pure_model"),
                        "純歷史": at.get("pure_history"),
                        "隨機": at.get("random"),
                    }
                )
        except Exception:
            pass
    st.sidebar.caption(capture.get("disclaimer", "Capture 不是分類準確率。"))


def render(df, capture, missed, budgets, versions, snap):
    st.header("② 車流模擬與回測（延伸 demo）")
    st.caption(
        "行政區鎖定：**永康區**｜塞車調速＋慢速風向流動｜點擊道路看資訊／改動｜假車流非實測"
    )
    st.warning(
        "流動像風向、塞車越嚴重越慢；流量／塞車由風險、路長、速限合成。"
        "建設改善用國外 CMF。回測沿用 Capture／EB（112–113→114）。"
    )

    # 左側先放回測數據
    render_backtest_sidebar(capture, missed, snap, versions)

    budget = st.sidebar.slider(
        "預設預算方案（萬）",
        min_value=100,
        max_value=10000,
        value=1000,
        step=50,
        key="p2_budget",
        help="區間 100 萬～1 億（10,000 萬）",
    )
    # 動態打包（不再只限預先算好的 500/1000/2000）
    try:
        from web.data_loader import build_budget

        b = build_budget(int(budget))
    except Exception:
        b = budgets.get(str(budget)) or budgets.get("1000") or {"items": [], "n": 0, "delta_model": 0}
    default_ids = [x["segment_id"] for x in b.get("items", [])]

    rec = df["recommend"].fillna(False).astype(bool) if "recommend" in df.columns else False
    pool = df[rec | df["in_model_top10"].fillna(False)].copy()
    if pool.empty:
        pool = df.nlargest(200, "r")
    name_map = pool.set_index("segment_id")["name"].fillna("").to_dict()
    labels = {
        sid: place_label({"name": name_map.get(sid, ""), "unit_type": ""}) or sid
        for sid in pool["segment_id"]
    }

    if "construction_set" not in st.session_state:
        st.session_state["construction_set"] = list(default_ids)
    if st.sidebar.button("載入預算預設方案"):
        st.session_state["construction_set"] = list(default_ids)
        st.rerun()

    chosen = st.multiselect(
        "建設地點（預算預設＋手動加選）",
        options=pool["segment_id"].tolist(),
        default=[x for x in st.session_state["construction_set"] if x in set(pool["segment_id"])],
        format_func=lambda sid: labels.get(sid, sid),
    )
    st.session_state["construction_set"] = chosen
    selected = set(chosen)

    sim = apply_cmf_after(df, selected)
    delta_total = float(sim.loc[sim["segment_id"].isin(selected), "delta_sim"].sum())
    eb_before = float(sim.loc[sim["segment_id"].isin(selected), "eb"].sum()) if selected else 0.0
    eb_after = float(sim.loc[sim["segment_id"].isin(selected), "eb_after"].sum()) if selected else 0.0
    cong_drop = float(
        (sim.loc[sim["changed"], "cong_before"] - sim.loc[sim["changed"], "cong_after"]).sum()
    ) if sim["changed"].any() else 0.0

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("已選建設處數", len(selected))
    c2.metric("選集 EB（前→後）", f"{eb_before:.1f} → {eb_after:.1f}")
    c3.metric("CMF 模擬少件", f"{delta_total:.2f}")
    c4.metric("塞車指數下降合計", f"{cong_drop:.2f}")

    view = st.radio("地圖切換", ["施工前假車流", "施工後假車流", "前後並陳"], horizontal=True)
    show_df = sim.copy()

    def _draw(col_flow: str, col_cong: str, title: str, key: str, top: int = 70):
        phase = "after" if "after" in col_cong else "before"
        with st.spinner("繪製永康路網（塞車＋風向流動）…"):
            m = flow_map(
                show_df,
                col_flow,
                col_cong,
                title,
                selected,
                animate_top=top,
                phase=phase,
            )
        ret = st_folium(
            m,
            height=720,
            width=None,
            use_container_width=True,
            key=key,
            returned_objects=["last_object_clicked", "last_object_clicked_tooltip"],
        )
        # 點擊回傳 → 下方道路卡
        clicked = None
        if ret:
            obj = ret.get("last_object_clicked") or {}
            tip = ret.get("last_object_clicked_tooltip")
            if obj.get("lat") is not None and obj.get("lng") is not None:
                clicked = _nearest_segment(show_df, float(obj["lat"]), float(obj["lng"]))
            elif tip:
                hit = show_df[show_df["name"].fillna("").astype(str) == str(tip)]
                if hit.empty:
                    # place_label 可能是（交叉路口）
                    pass
                else:
                    clicked = hit.iloc[0]
        if clicked is not None:
            _show_road_card(clicked, cong_col=col_cong, flow_col=col_flow, selected=selected)
        else:
            st.caption("提示：點地圖上的道路／綠線，可看道路資訊與「改了那些東西」。")
        return ret

    if view == "前後並陳":
        left, right = st.columns(2)
        with left:
            st.subheader("施工前｜塞車＋風向流動")
            _draw("q_before", "cong_before", "施工前・塞車／風向", "p2_before", top=50)
        with right:
            st.subheader("施工後｜改動後紓解示意")
            _draw("q_after", "cong_after", "施工後・塞車／風向", "p2_after", top=50)
    else:
        if view.startswith("施工前"):
            st.subheader("施工前假車流｜塞車調速・慢速風向")
            _draw("q_before", "cong_before", "施工前假車流", "p2_q_before")
        else:
            st.subheader("施工後假車流｜看綠線改動與紓解")
            _draw("q_after", "cong_after", "施工後假車流", "p2_q_after")

    # 已改動清單
    changed_df = show_df[show_df["changed"]].copy()
    if not changed_df.empty:
        st.subheader("本次施工模擬・改動摘要")
        table = pd.DataFrame(
            {
                "道路": changed_df.apply(place_label, axis=1),
                "工法": changed_df["treatment_short"]
                if "treatment_short" in changed_df.columns
                else changed_df["treatment"],
                "具體計畫": changed_df["action_plan"]
                if "action_plan" in changed_df.columns
                else changed_df["treatment"],
                "塞車前": changed_df["cong_before"].map(cong_label),
                "塞車後": changed_df["cong_after"].map(cong_label),
                "EB前": changed_df["eb"].round(2),
                "EB後": changed_df["eb_after"].round(2),
                "改動說明": changed_df["change_note"],
            }
        )
        st.dataframe(table, use_container_width=True, hide_index=True)

    st.subheader("模型回測數字（既有產出，不重訓）")
    st.caption("建設改善＝CMF 模擬；回測＝112–113→114 時間驗證。")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Capture@10% 模型", f"{capture.get('Capture_model_10pct', 0):.1%}")
    m2.metric("Capture@10% 熱點", f"{capture.get('Capture_hotspot113_10pct', 0):.1%}")
    m3.metric("隨機基準@10%", f"{capture.get('Capture_random_10pct_mean', 0):.1%}")
    m4.metric("路長覆蓋@10%", f"{capture.get('length_coverage_model_10pct', 0):.1%}")

    # 最下方：預測 vs 真實並陳圖（給評審看的證明）
    render_backtest_proof(df, capture, missed)

    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "district": "永康區",
        "budget_tier": budget,
        "selected": list(selected),
        "delta_sim_total": round(delta_total, 3),
        "cong_drop_sum": round(cong_drop, 3),
        "eb_before": round(eb_before, 3),
        "eb_after": round(eb_after, 3),
        "note": "塞車調速＋慢速風向 AntPath；點擊看道路／改動",
    }
    RISK.mkdir(exist_ok=True)
    (RISK / "fake_traffic_demo.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
