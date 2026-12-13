"""臺南路口風險系統 — 三版面入口。"""

from __future__ import annotations

import streamlit as st

from app.common import load_data
from app import page_analysis, page_traffic_demo, page_vision_alert


def _inject_no_black_flash_css() -> None:
    """避免重跑／地圖 iframe 短暫黑屏：強制淺底＋Leaflet 淺灰底。"""
    st.markdown(
        """
<style>
  html, body, .stApp, [data-testid="stAppViewContainer"],
  [data-testid="stHeader"], [data-testid="stSidebar"],
  [data-testid="stSidebarContent"], section.main {
    background-color: #ffffff !important;
  }
  /* 地圖載入前不要黑底 */
  iframe, .stApp iframe {
    background-color: #f0f0f0 !important;
  }
  .leaflet-container {
    background: #e8e8e8 !important;
  }
  /* 減少重跑時整頁閃黑 */
  div[data-testid="stStatusWidget"] {
    background: #ffffff !important;
  }
</style>
""",
        unsafe_allow_html=True,
    )


def main():
    st.set_page_config(
        page_title="永康路口風險｜三版面",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    _inject_no_black_flash_css()
    st.title("臺南路口風險與改善排序系統")
    st.warning("此舊版介面已停用：公式說明停在舊模型。請改用 FastAPI 新網站。")

    df, capture, missed, budgets, versions, snap = load_data()
    st.caption(
        f"鎖定：永康｜資料年：112–114（特徵僅 112–113）｜"
        f"{versions.get('data_updated', '見 risk/run_versions.json')}｜"
        f"①主作品 NB＋EB｜②③為延伸 demo"
    )

    # 先選版面；① 的圖層／篩選會在 page 內、算法之上
    page = st.sidebar.radio(
        "主版面",
        [
            "① 事故與建設分析（主）",
            "② 車流模擬與回測（延伸）",
            "③ 影像風險與通報（延伸）",
        ],
        key="main_page_radio",
    )

    args = (df, capture, missed, budgets, versions, snap)
    if page.startswith("①"):
        page_analysis.render(*args)
    elif page.startswith("②"):
        page_traffic_demo.render(*args)
    else:
        page_vision_alert.render(*args)

    # 清快取放側欄最底，避免插在圖層／篩選中間
    st.sidebar.markdown("---")
    if st.sidebar.button("清除快取並重載", key="clear_cache_btn"):
        st.cache_data.clear()
        st.rerun()


if __name__ == "__main__":
    main()
