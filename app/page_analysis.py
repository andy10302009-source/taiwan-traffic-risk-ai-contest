"""版面 1：事故與建設分析（主作品）。"""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

from app.common import (
    CLEAN,
    RISK,
    YK_BOUNDS,
    build_risk_map,
    format_reasons,
    improve_text,
    layer_value_col,
    place_label,
)


def render_algo_sidebar(capture, missed, snap, versions=None, *, below_controls: bool = False):
    """版面①左側：算法＋做法＋關鍵數字。below_controls=True 時整段預設摺疊，固定在圖層／篩選之下。"""
    st.sidebar.markdown("---")
    if below_controls:
        st.sidebar.caption("↓ 算法說明在控制項下方（預設收合）")
    st.sidebar.markdown("## 算法與做法")
    with st.sidebar.expander("① 主算法（給評審）", expanded=False):
        st.markdown(
            """
**主模型：NB／Poisson ＋ EB**（對齊 HSM 思路）

1. **去重**：日期＋時間＋類別＋經緯度五位  
2. **吸附**：路口 25m → 其餘路段 30m（OSMnx highway）  
3. **防洩漏**：特徵只用 112–113；114 只當答案  
4. **EB**：`w·μ+(1−w)·觀測` → 期望件數（非機率）  
5. **PSI**：`eb−μ` 超額風險（文獻 hotspot 對照）  
6. **r＝EB／路長**：無全市 AADT 時的 exposure  
7. **Capture@k**：前 k% 抓住多少實際事故  
8. **CMF**：Clearinghouse 概念；只排序、非保證  
"""
        )
    with st.sidebar.expander("做法／限制（誠信）", expanded=False):
        st.markdown(
            """
- 無全市 AADT → 分母用**路長**（HSM 理想用車流量）  
- CMF **未**經臺南前後校正  
- 件數＜5：**不解讀**原因／工法  
- 雨夜等占比＝**相關非因果**  
- YOLO／假車流＝延伸，**非**主模型  
"""
        )
    with st.sidebar.expander("網路學習對照", expanded=False):
        st.markdown(
            """
- **HSM／EB／PSI**：美公路安全手冊公開方法  
- **CMF Clearinghouse**：工法係數與適用情境  
- **運研所**：機車待轉／左轉專用、行人時相指引  
- **OSMnx**：路網與路口節點（已整合）  
- **crashmap** 等開源：只學習 API 設計，不強制依賴  
詳見 `docs/學習筆記_網路上工具與方法.md`
"""
        )
    with st.sidebar.expander("對照算法", expanded=False):
        st.markdown(
            """
- 對照：LightGBM Poisson（限制複雜度）  
- 敏感度：熱點／純模型／EB／隨機  
- 評估：Capture@10／20／30%、MAE／偏差  
- 不以 R² 當主指標  
"""
        )
        if versions:
            st.caption(f"版本：{versions.get('data_updated', '見 run_versions.json')}")

    with st.sidebar.expander("回測／Capture 數字", expanded=False):
        st.metric("Capture@10% 模型", f"{capture.get('Capture_model_10pct', 0):.1%}")
        st.metric("Capture@10% 熱點", f"{capture.get('Capture_hotspot113_10pct', 0):.1%}")
        st.metric("隨機基準@10%", f"{capture.get('Capture_random_10pct_mean', 0):.1%}")
        st.metric("路長覆蓋@10%", f"{capture.get('length_coverage_model_10pct', 0):.1%}")
        st.caption(
            f"@20% 模型 {capture.get('Capture_model_20pct', 0):.1%}｜"
            f"@30% {capture.get('Capture_model_30pct', 0):.1%}"
        )
        st.caption(f"漏網主案例：{place_label(missed)}")
        if snap:
            st.caption(
                f"吸附 {snap.get('snap_rate', 0):.1%}｜未吸附 {snap.get('n_unsnapped_within_or_beyond_30m', '—')} 件"
            )


def render_metrics_panel(capture, missed, snap):
    """相容舊呼叫：改導向完整左側算法欄。"""
    render_algo_sidebar(capture, missed, snap)


def _human_docs_capture(capture: dict) -> None:
    st.markdown(
        f"""
- **模型前 10% 地點**約抓住答案年事故的 **{capture.get('Capture_model_10pct', 0):.1%}**
- **只看 113 熱點**約抓住 **{capture.get('Capture_hotspot113_10pct', 0):.1%}**
- **隨機選 10%**大約只有 **{capture.get('Capture_random_10pct_mean', 0):.1%}**（基準線）
- 前 10% 地點約占道路總長 **{capture.get('length_coverage_model_10pct', 0):.1%}**
"""
    )
    st.caption("Capture 不是準確率；本頁不展示答案年件數，完整對照請到版面②。")


def render_docs(df, capture, missed):
    st.subheader("Capture 多門檻（給評審看的數字）")
    _human_docs_capture(capture)
    with st.expander("看完整 Capture／覆蓋率數值表"):
        st.table(
            pd.DataFrame(
                [
                    {"項目": k, "數值": v}
                    for k, v in capture.items()
                    if "Capture" in k or "length_coverage" in k
                ]
            )
        )
    if (RISK / "sensitivity.json").exists():
        st.subheader("敏感度：熱點／純模型／EB")
        sens = json.loads((RISK / "sensitivity.json").read_text(encoding="utf-8"))
        at = sens.get("at_10pct", {})
        st.markdown(
            f"- EB 排序：{at.get('EB_r', '—')}\n"
            f"- 113 熱點：{at.get('hotspot_113', '—')}\n"
            f"- 純模型：{at.get('pure_model', '—')}\n"
            f"- 純歷史：{at.get('pure_history', '—')}\n"
            f"- 隨機：{at.get('random', '—')}"
        )
    st.subheader("漏網地點（用人話）")
    cases = missed.get("cases") or [missed]
    for i, c in enumerate(cases[:5], 1):
        st.markdown(
            f"**{i}. {place_label(c)}** — 訓練期約 "
            f"{int(c.get('y_112') or 0) + int(c.get('y_113') or 0)} 件；"
            f"可能偏向機車 {float(c.get('pct_motorcycle', 0)):.0%}、"
            f"無號誌 {float(c.get('pct_no_signal', 0)):.0%}。"
        )
    common = missed.get("common_features") or {}
    if common:
        st.caption(
            f"共同傾向：機車 {common.get('mean_pct_motorcycle', '—')}、"
            f"無號誌 {common.get('mean_pct_no_signal', '—')}（相關非因果）"
        )
    st.info(
        "誠信：無全市車流量；CMF 僅排序參考；件數<5 不解讀；YOLO 非主模型。"
        "即時影像見版面 ③。"
    )


def render_map_budget(df, capture, missed, budgets, snap, versions=None):
    missed_id = missed["segment_id"]
    # —— 左控制板最上（必須在算法之前）——
    st.sidebar.markdown("## 地圖控制")
    layer_opts = [
        "112 年件數（真實）",
        "113 年件數（真實）",
        "模型預期風險",
    ]
    layer = st.sidebar.radio("地圖圖層", layer_opts, index=2, key="p1_map_layer")
    vcol = layer_value_col(layer)
    budget = st.sidebar.slider(
        "預算檔位（萬）",
        min_value=100,
        max_value=10000,
        value=1000,
        step=50,
        key="p1_budget",
        help="區間 100 萬～1 億（10,000 萬）",
    )
    st.sidebar.markdown("### 篩選器")
    f_ped = st.sidebar.checkbox("行人偏高", False, key="p1_f_ped")
    f_moto = st.sidebar.checkbox("機車偏高", False, key="p1_f_moto")
    f_night = st.sidebar.checkbox("夜間偏高", False, key="p1_f_night")
    f_school = st.sidebar.checkbox("近學區", False, key="p1_f_school")
    f_ix = st.sidebar.checkbox("僅路口單元", False, key="p1_f_ix")
    f_seg = st.sidebar.checkbox("僅路段單元", False, key="p1_f_seg")

    # 依圖層決定底圖樣本：112／113＝該年有事故的前段；模型＝前 10% 風險
    if layer.startswith("112") and "y_112" in df.columns:
        base = df[df["y_112"].fillna(0).astype(float) > 0].copy()
        show = base.nlargest(min(400, len(base)), "y_112")
        if missed_id in set(df["segment_id"]) and missed_id not in set(show["segment_id"]):
            show = pd.concat([show, df[df["segment_id"] == missed_id]], ignore_index=True)
        n_drop = 0
    elif layer.startswith("113") and "y_113" in df.columns:
        base = df[df["y_113"].fillna(0).astype(float) > 0].copy()
        show = base.nlargest(min(400, len(base)), "y_113")
        if missed_id in set(df["segment_id"]) and missed_id not in set(show["segment_id"]):
            show = pd.concat([show, df[df["segment_id"] == missed_id]], ignore_index=True)
        n_drop = 0
    else:
        show = df[df["in_model_top10"] | df["in_hot_top10"] | (df["segment_id"] == missed_id)].copy()
        # 樣本不足（訓練期件數偏少）不進熱力圖：避免「0 件／無原因」路口誤當熱點
        if "sample_insufficient" in show.columns:
            ok_sample = show["sample_insufficient"].fillna(0).astype(int) == 0
            keep_missed = show["segment_id"] == missed_id
            n_drop = int((~ok_sample & ~keep_missed).sum())
            show = show[ok_sample | keep_missed].copy()
        else:
            n_drop = 0
        # 版面①只用訓練期觀測（不含答案年）
        if "y_train" in show.columns:
            has_obs = show["y_train"].fillna(0).astype(float) > 0
            keep_missed = show["segment_id"] == missed_id
            n_drop += int((~has_obs & ~keep_missed).sum())
            show = show[has_obs | keep_missed].copy()

    if f_ped:
        show = show[show["pct_pedestrian"] >= 0.25]
    if f_moto:
        show = show[show["pct_motorcycle"] >= 0.25]
    if f_night:
        show = show[show["pct_night"] >= 0.25]
    if f_school and "near_school" in show.columns:
        show = show[show["near_school"].fillna(0).astype(int) == 1]
    if f_ix and "unit_type" in show.columns:
        show = show[show["unit_type"] == "intersection"]
    if f_seg and "unit_type" in show.columns:
        show = show[show["unit_type"] == "segment"]
    if show.empty:
        # 後備：仍排除樣本不足
        pool = df.copy()
        if "sample_insufficient" in pool.columns and not layer.startswith(("112", "113")):
            pool = pool[pool["sample_insufficient"].fillna(0).astype(int) == 0]
        sort_c = vcol if vcol in pool.columns else "r"
        show = pool.nlargest(200, sort_c) if not pool.empty else df.nlargest(200, "r")

    # 地圖視野：None＝全永康行政區；有 segment_id＝放大該路口／路段
    if "p1_map_focus" not in st.session_state:
        st.session_state["p1_map_focus"] = None
    if "selected_id" not in st.session_state:
        st.session_state["selected_id"] = missed_id

    sort_c = vcol if vcol in show.columns else "r"
    options = show.sort_values(sort_c, ascending=False)["segment_id"].tolist()
    if missed_id not in options and missed_id in set(df["segment_id"]):
        options = [missed_id] + options
    # 若先前選到已排除的樣本不足點，改回第一個有效點
    if st.session_state.get("selected_id") not in options and options:
        st.session_state["selected_id"] = options[0]
        if st.session_state.get("p1_map_focus") not in options:
            st.session_state["p1_map_focus"] = None

    def _fmt(sid: str) -> str:
        hit = df[df["segment_id"] == sid]
        if hit.empty:
            return place_label({"name": sid})
        return place_label(hit.iloc[0])

    pick = st.sidebar.selectbox(
        "地點選取（路名）",
        options,
        index=options.index(st.session_state["selected_id"])
        if st.session_state["selected_id"] in options
        else 0,
        format_func=_fmt,
        key="p1_place_select",
    )
    # 側欄改選 → 同步放大（首次載入只記錄、不強制放大，維持全區）
    if "_p1_last_pick" not in st.session_state:
        st.session_state["_p1_last_pick"] = pick
        st.session_state["selected_id"] = pick
    elif pick != st.session_state["_p1_last_pick"]:
        st.session_state["_p1_last_pick"] = pick
        st.session_state["selected_id"] = pick
        st.session_state["p1_map_focus"] = pick

    # 算法整段摺疊，固定在控制項之下
    render_algo_sidebar(capture, missed, snap, versions, below_controls=True)

    c_zoom1, c_zoom2 = st.columns([1, 3])
    with c_zoom1:
        if st.button("回到全永康區", key="p1_reset_district"):
            st.session_state["p1_map_focus"] = None
            st.rerun()
    with c_zoom2:
        foc = st.session_state.get("p1_map_focus")
        if foc:
            st.caption(f"目前放大：{_fmt(foc)}｜點地圖其他點可切換；或按左側回到全區")
        else:
            st.caption("預設視野：全永康行政區｜點風險點會放大到該路口／路段")

    focus_sid = st.session_state.get("p1_map_focus")
    focus_row = None
    if focus_sid:
        hit = df[df["segment_id"] == focus_sid]
        if not hit.empty:
            focus_row = hit.iloc[0]

    # 大地圖：側欄可切 112／113 真實件數 或 模型風險
    st.subheader(f"永康風險地圖｜{layer}")
    if layer.startswith("112") and "y_112" in df.columns:
        st.caption(f"顯示 112 年真實傷亡分布｜全區合計約 **{int(df['y_112'].fillna(0).sum())}** 件（特徵年，非答案）。")
    elif layer.startswith("113") and "y_113" in df.columns:
        st.caption(f"顯示 113 年真實傷亡分布｜全區合計約 **{int(df['y_113'].fillna(0).sum())}** 件（特徵年，非答案）。")
    elif n_drop:
        st.caption(
            f"已自地圖排除 **{n_drop}** 處「樣本不足／無觀測」單元"
            "（訓練期件數偏少或 0 件，不解讀原因／工法，不應當熱點）。"
        )
    if vcol not in df.columns and layer.startswith(("112", "113")):
        st.warning(f"缺少欄位 {vcol}，請按側欄「清除快取並重載」。改顯示模型風險。")
        layer = "模型預期風險"
        vcol = "r"
    q_series = df[vcol].fillna(0).astype(float) if vcol in df.columns else df["r"]
    # 穩定 key：勿把 focus／筆數編進 key，否則每次點選整張地圖重掛＝黑閃
    map_center = None
    map_zoom = None
    if focus_row is not None and pd.notna(focus_row.get("lat")) and pd.notna(focus_row.get("lon")):
        map_center = [float(focus_row["lat"]), float(focus_row["lon"])]
        map_zoom = 16
    out = st_folium(
        build_risk_map(
            show,
            layer,
            missed_id,
            q_series,
            focus_row=focus_row,
            district_bounds=YK_BOUNDS,
            value_col=vcol,
        ),
        width=None,
        height=820,
        returned_objects=["last_object_clicked"],
        key=f"p1_map_{layer}",
        use_container_width=True,
        center=map_center,
        zoom=map_zoom,
    )

    selected = st.session_state.get("selected_id", pick)
    if out and out.get("last_object_clicked"):
        lat = out["last_object_clicked"].get("lat")
        lon = out["last_object_clicked"].get("lng")
        if lat is not None:
            tmp = show.dropna(subset=["lat", "lon"]).copy()
            if not tmp.empty:
                tmp["d"] = (tmp["lat"] - lat) ** 2 + (tmp["lon"] - lon) ** 2
                clicked_id = tmp.nsmallest(1, "d").iloc[0]["segment_id"]
                # 只改 session_state，不再強制 st.rerun（地圖互動已會重跑一次）
                st.session_state["selected_id"] = clicked_id
                st.session_state["p1_map_focus"] = clicked_id
                st.session_state["_p1_last_pick"] = clicked_id
                selected = clicked_id
    st.session_state["selected_id"] = selected
    r = df[df["segment_id"] == selected]
    r = (r if not r.empty else df[df["segment_id"] == missed_id]).iloc[0]
    insuf = int(r.get("sample_insufficient", 0)) == 1
    place = place_label(r)
    kind = "交叉路口" if str(r.get("unit_type")) == "intersection" else "路段"

    st.divider()
    col_a, col_b = st.columns([1, 1], gap="large")
    with col_a:
        st.subheader(f"這裡發生什麼？｜{place}")
        st.caption(f"類型：{kind}")
        if insuf:
            st.error("此處訓練期事故偏少，資料不足以解讀原因或建議工法，請先現場勘查。")
            st.write(
                f"訓練期（112／113）約 **{int(r.get('y_112') or 0)}**／**{int(r.get('y_113') or 0)}** 件。"
            )
        else:
            psi = float(r.get("psi") or (float(r.get("eb") or 0) - float(r.get("mu_nb") or 0)))
            st.markdown(
                f"""
- **訓練期真實（112／113）**：約 **{int(r.get('y_112') or 0)}**／**{int(r.get('y_113') or 0)}** 件  
- **相對風險**：比全市平均大約高／偏低 **{r['pct_above_city']}%**（以單位長度風險估計）  
- **EB 期望件數**：{float(r.get('eb') or 0):.2f}｜**PSI 超額**：{psi:.2f}（EB−預測，HSM 對照）  
- **可能原因**：{format_reasons(r['reasons'])}
"""
            )
            # 白話占比，不用程式碼塊
            st.markdown("**現場特徵（白話）**")
            bullets = []
            if float(r["pct_motorcycle"]) >= 0.25:
                bullets.append(f"機車相關占比較高（約 {float(r['pct_motorcycle']):.0%}）")
            if float(r["pct_pedestrian"]) >= 0.15:
                bullets.append(f"行人相關占比較高（約 {float(r['pct_pedestrian']):.0%}）")
            if float(r["pct_night"]) >= 0.25:
                bullets.append(f"夜間事故占比偏高（約 {float(r['pct_night']):.0%}）")
            if float(r["pct_no_signal"]) >= 0.4:
                bullets.append(f"較多無號誌情境（約 {float(r['pct_no_signal']):.0%}）")
            if int(r.get("near_school", 0) or 0) == 1:
                bullets.append("靠近學校（約 150 公尺內）")
            if r.get("road_class"):
                bullets.append(f"道路類型：{r.get('road_class')}")
            if not bullets:
                bullets.append("尚無特別突出的單一型態，建議搭配現場勘查。")
            for b in bullets:
                st.markdown(f"- {b}")

    with col_b:
        st.subheader("具體建議更改方案")
        if insuf:
            st.write("暫不建議具體工項；優先現場確認視距、號誌與機車動線。")
        else:
            st.success(improve_text(r))
            if r.get("recommend"):
                short = r.get("treatment_short") or str(r.get("treatment") or "").split("｜")[0]
                plan = r.get("action_plan") or improve_text(r)
                st.markdown(
                    f"""
1. **主工法**：{short}  
2. **現場作為**：{plan}  
3. **預期效果（CMF 模擬）**：期望件數約由 **{r['eb']:.1f}** 降至 **{r['mu_after']:.1f}**  
4. **成本等級**：{r.get('cost_level', '—')}（示意）  
5. **下一步**：現場勘查確認空間、既有號誌與用地後再定案
"""
                )
            st.caption(str(r.get("cmf_disclaimer", "依國外 CMF 模擬，僅作優先排序參考。本頁不含答案年件數。")))

    st.divider()
    label = "1億" if int(budget) >= 10000 else f"{int(budget)} 萬"
    st.subheader(f"預算改善清單（{label}）")
    try:
        from web.data_loader import build_budget

        b = build_budget(int(budget))
    except Exception:
        b = budgets.get(str(budget)) or {"items": [], "n": 0, "delta_model": 0}
    st.write(
        f"預算 **{label}**（已用 {b.get('spent', '—')} 萬）｜共納入 **{b['n']}** 處；"
        f"模型排序模擬約少 **{b['delta_model']}** 件，"
        f"若改跟熱點排則約少 **{b.get('delta_hotspot_same_budget', '—')}** 件。"
        f"{b.get('disclaimer', '')}"
    )
    items = pd.DataFrame(b["items"])
    if not items.empty:
        # 對照 cards 取原因
        card_map = df.set_index("segment_id")
        rows = []
        for _, it in items.iterrows():
            sid = it["segment_id"]
            row = card_map.loc[sid] if sid in card_map.index else None
            if row is None:
                place_n, cause = it.get("name") or "（未知名）", "—"
                improve = it.get("treatment", "—")
            else:
                place_n = place_label(row)
                cause = format_reasons(row.get("reasons"))
                improve = improve_text(row)
            rows.append(
                {
                    "地點": place_n,
                    "可能原因": cause,
                    "如何改善": improve,
                    "模擬少件": it.get("delta"),
                    "成本等級": it.get("cost_level", "—"),
                }
            )
        show_tbl = pd.DataFrame(rows)
        st.dataframe(show_tbl, use_container_width=True, hide_index=True)
        st.download_button(
            "匯出改善清單 CSV",
            show_tbl.to_csv(index=False).encode("utf-8-sig"),
            file_name=f"budget_improve_{budget}.csv",
            mime="text/csv",
        )
    if b.get("not_selected_high_risk"):
        with st.expander("預算不足、尚未納入但風險仍高的地點"):
            left = []
            for it in b["not_selected_high_risk"]:
                sid = it.get("segment_id")
                row = df[df["segment_id"] == sid]
                if row.empty:
                    continue
                rr = row.iloc[0]
                left.append(
                    {
                        "地點": place_label(rr),
                        "可能原因": format_reasons(rr.get("reasons")),
                        "如何改善": improve_text(rr),
                    }
                )
            if left:
                st.dataframe(pd.DataFrame(left), use_container_width=True, hide_index=True)


def render(df, capture, missed, budgets, versions, snap):
    st.header("① 事故與建設分析（主作品）")
    st.caption("點地圖看「可能原因」與「如何改善」。影像即時分析請切換版面 ③。")
    sub = st.radio("本頁區塊", ["地圖與預算", "說明數字"], horizontal=True)
    if sub == "說明數字":
        render_algo_sidebar(capture, missed, snap, versions)
        render_docs(df, capture, missed)
    else:
        render_map_budget(df, capture, missed, budgets, snap, versions)
