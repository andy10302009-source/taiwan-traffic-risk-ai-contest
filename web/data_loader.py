"""載入風險資料（無 Streamlit 依賴）。"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from functools import wraps
from pathlib import Path

import numpy as np
import pandas as pd
from shapely import wkt

from web import visitor

ROOT = Path(__file__).resolve().parents[1]
RISK = ROOT / "risk"
FEAT = ROOT / "features"
ALERTS = ROOT / "alerts"
YK_BOUNDS = [[22.985, 120.205], [23.075, 120.295]]
YK_CENTER = [23.03, 120.25]


_COMPUTE_LOCK = threading.RLock()


_CACHE_PACKS = 4  # 同時保留幾個資料包（不同訪客可能各看一區）


def _pack_key() -> str:
    """目前請求用的資料包；檔案更新後 key 會變，自動重讀。不在網頁請求中則固定為空字串。"""
    s = visitor.state()
    if s is None:
        return ""
    if "pack_key" not in s:
        from web.cities import city_paths

        risk = city_paths()["risk"]
        cards = risk / "segment_cards.json"
        s["pack_key"] = f"{risk}|{cards.stat().st_mtime_ns if cards.exists() else 0}"
    return s["pack_key"]


def _cached_until_cleared(fn):
    """依資料包快取，到 cache_clear() 為止。

    與 lru_cache 的差別：同時到達的請求只算一次；計算途中若切換縣市／專案，
    舊資料不會被存成新縣市的結果，而是重算。
    """
    state: dict = {"gen": 0}
    values: OrderedDict = OrderedDict()
    guard = threading.Lock()

    @wraps(fn)
    def wrapper():
        key = _pack_key()
        with guard:
            if key in values:
                return values[key]
        with _COMPUTE_LOCK:
            while True:
                with guard:
                    if key in values:
                        return values[key]
                    gen = state["gen"]
                value = fn()
                with guard:
                    if gen == state["gen"]:
                        values[key] = value
                        while len(values) > _CACHE_PACKS:
                            values.popitem(last=False)
                        return value

    def cache_clear() -> None:
        with guard:
            state["gen"] += 1
            values.clear()

    wrapper.cache_clear = cache_clear
    return wrapper


def place_label(row) -> str:
    """優先用交叉口街道交界名（如 中正南路 × 中華路）。"""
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
    if ut == "intersection" or name.startswith("路口_"):
        return "（交叉路口）"
    # 最後手段：仍給可讀標籤，避免清單出現「未知」
    sid = str(row.get("segment_id") or "").strip()
    return f"路段{sid}" if sid else "（路段）"


def fill_blank_segment_names(segs: pd.DataFrame, max_dist_m: float = 180.0) -> pd.DataFrame:
    """為 OSM 無名路段補最近具名道路顯示名（例：近中正北路、近中華路／南台街）。"""
    if segs is None or segs.empty or "wkt" not in segs.columns:
        return segs
    out = segs.copy()
    if "name" not in out.columns:
        out["name"] = ""
    out["name"] = out["name"].fillna("").astype(str)
    blank_ix = out.index[
        (out["unit_type"].astype(str) == "segment")
        & (out["name"].str.strip() == "")
    ]
    if len(blank_ix) == 0:
        return out
    try:
        import geopandas as gpd
    except Exception:
        return out

    def _is_minor(nm: str) -> bool:
        return ("巷" in nm) or ("弄" in nm)

    def _rank_key(item: tuple[float, str]) -> tuple:
        dist, nm = item
        return (dist, 1 if _is_minor(nm) else 0, len(nm), nm)

    work = out[["segment_id", "unit_type", "name", "wkt"]].copy()
    work["geometry"] = work["wkt"].map(wkt.loads)
    gdf = gpd.GeoDataFrame(work, geometry="geometry", crs="EPSG:4326")
    try:
        gdf = gdf.to_crs(3826)
        buf_m = float(max_dist_m)
    except Exception:
        buf_m = max_dist_m / 111_320.0  # 粗略經緯度緩衝

    named = gdf[
        (gdf["unit_type"].astype(str) == "segment")
        & (gdf["name"].str.strip() != "")
        & (~gdf["name"].str.startswith("路口_"))
    ][["segment_id", "name", "geometry"]].copy()
    blank = gdf.loc[blank_ix, ["segment_id", "geometry"]].copy()
    if named.empty or blank.empty:
        return out

    # 緩衝後空間連接，再算真實距離 → 可同時拿到「接觸路」與稍遠主幹道
    blank_buf = blank.copy()
    blank_buf["geometry"] = blank_buf.geometry.buffer(buf_m)
    try:
        joined = gpd.sjoin(
            named.rename(columns={"segment_id": "near_id", "name": "near_name"}),
            blank_buf.rename(columns={"segment_id": "blank_id"}),
            predicate="intersects",
            how="inner",
        )
    except Exception:
        return out
    if joined.empty or "blank_id" not in joined.columns:
        return out

    blank_geom = blank.set_index("segment_id")["geometry"]
    filled: dict[str, str] = {}
    for blank_id, grp in joined.groupby("blank_id", sort=False):
        try:
            bg = blank_geom.loc[str(blank_id)] if str(blank_id) in blank_geom.index else blank_geom.loc[blank_id]
        except Exception:
            continue
        cand: dict[str, float] = {}
        for _, r in grp.iterrows():
            nm = str(r.get("near_name") or "").strip()
            if not nm:
                continue
            try:
                d = float(bg.distance(r.geometry))
            except Exception:
                d = 9999.0
            if nm not in cand or d < cand[nm]:
                cand[nm] = d
        if not cand:
            continue
        ranked = sorted(cand.items(), key=lambda kv: _rank_key((kv[1], kv[0])))
        names = [nm for nm, _ in ranked[:2]]
        dists = [cand[nm] for nm in names]
        d0 = dists[0]
        if len(names) >= 2 and dists[1] <= max_dist_m and dists[1] <= max(d0 * 2.5, d0 + 45):
            # 兩條都是主幹 → A／B；否則主幹優先單名
            if not _is_minor(names[0]) and not _is_minor(names[1]):
                label = f"近{names[0]}／{names[1]}"
            elif not _is_minor(names[0]):
                label = names[0] if d0 <= 25 else f"近{names[0]}"
            else:
                label = f"近{names[0]}／{names[1]}"
        elif d0 <= 25:
            label = names[0]
        else:
            label = f"近{names[0]}"
        filled[str(blank_id)] = label

    if filled:
        mapped = out.loc[blank_ix, "segment_id"].astype(str).map(filled)
        out.loc[blank_ix, "name"] = mapped.fillna("")
        still_mask = out.loc[blank_ix, "name"].astype(str).str.strip() == ""
        if still_mask.any():
            miss_ix = blank_ix[still_mask.to_numpy()]
            out.loc[miss_ix, "name"] = "近路段" + out.loc[miss_ix, "segment_id"].astype(str)
    return out


def build_junction_name_map(segs: pd.DataFrame, buffer_m: float = 35.0) -> dict[str, str]:
    """由鄰近路段 OSM 路名組成交叉口交界名：A × B（× C）。"""
    try:
        import geopandas as gpd
    except Exception:
        return {}
    if segs is None or segs.empty or "wkt" not in segs.columns:
        return {}
    need = segs[["segment_id", "unit_type", "name", "wkt"]].copy()
    need["geometry"] = need["wkt"].map(wkt.loads)
    gdf = gpd.GeoDataFrame(need, geometry="geometry", crs="EPSG:4326")
    try:
        gdf = gdf.to_crs(3826)  # TWD97 / TM2 — 緩衝用公尺
    except Exception:
        pass
    ix = gdf[gdf["unit_type"].astype(str) == "intersection"][["segment_id", "geometry"]].rename(
        columns={"segment_id": "ix_id"}
    )
    rd = gdf[gdf["unit_type"].astype(str) == "segment"][["name", "geometry"]].copy()
    rd["name"] = rd["name"].fillna("").astype(str).str.strip()
    rd = rd[rd["name"] != ""]
    if ix.empty or rd.empty:
        return {}
    ix_buf = ix.copy()
    ix_buf["geometry"] = ix_buf.geometry.buffer(buffer_m if gdf.crs and gdf.crs.is_projected else 0.00028)
    joined = gpd.sjoin(rd, ix_buf, predicate="intersects", how="inner")
    if joined.empty or "ix_id" not in joined.columns:
        return {}
    out: dict[str, str] = {}
    for ix_id, grp in joined.groupby("ix_id"):
        raw: list[str] = []
        for n in grp["name"].tolist():
            n = str(n).strip()
            # OSM 偶有 list 字串
            if n.startswith("[") and "]" in n:
                continue
            if n and n not in raw:
                raw.append(n)
        # 主幹路名優先（少巷弄），最多 3 條
        majors = [n for n in raw if ("巷" not in n and "弄" not in n)]
        minors = [n for n in raw if n not in majors]
        seen = (majors + minors)[:3]
        if len(seen) >= 2:
            out[str(ix_id)] = " × ".join(seen)
        elif len(seen) == 1:
            out[str(ix_id)] = f"{seen[0]}交叉口"
    return out


def crash_form_breakdown(row) -> dict | None:
    """擦撞／追撞／交叉側撞／其他占比；欄位皆缺則回 None。"""
    cols = ("pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash")
    if not any(
        (hasattr(row, "index") and c in row.index)
        or (isinstance(row, dict) and c in row)
        for c in cols
    ):
        return None
    ss = float(row.get("pct_sideswipe") or 0)
    re_ = float(row.get("pct_rear_end") or 0)
    ang = float(row.get("pct_angle") or 0)
    oth = float(row.get("pct_other_crash") or 0)
    total = ss + re_ + ang + oth
    if total < 1e-9:
        return None
    parts = {
        "擦撞": ss / total,
        "追撞": re_ / total,
        "交叉／側撞": ang / total,
        "其他": oth / total,
    }
    top_label, top_pct = max(parts.items(), key=lambda x: x[1])
    return {
        "parts": parts,
        "top_label": top_label,
        "top_pct": top_pct,
        "clause": f"{top_label}較多（"
        + "、".join(
            f"{n}約 {int(round(p * 100))}%"
            for n, p in sorted(parts.items(), key=lambda x: -x[1])
            if p >= 0.05
        )[:80]
        + "）",
    }


def format_reasons(reasons, row=None) -> str:
    form = crash_form_breakdown(row) if row is not None else None
    form_clause = form["clause"] if form else None
    if isinstance(reasons, list):
        if not reasons:
            return "尚無足夠樣本可說明主因"
        bits = []
        attached = False
        for x in reasons:
            if not isinstance(x, dict):
                bits.append(str(x))
                continue
            lab = str(x.get("label", x))
            pct = x.get("pct", "")
            extra = x.get("form") or ""
            if extra:
                attached = True
            elif (
                form_clause
                and not attached
                and lab in {"機車相關", "路口衝突"}
            ):
                extra = form_clause
                attached = True
            piece = f"{lab}（約 {pct}%"
            if extra:
                piece += f"，{extra}"
            piece += "）"
            bits.append(piece)
        if form_clause and not attached:
            bits.append(f"碰撞型態（{form_clause}）")
        return "；".join(bits)
    text = str(reasons or "—")
    if form_clause and "擦撞" not in text and "追撞" not in text:
        text = f"{text}；碰撞型態（{form_clause}）"
    return text


def crash_event_causes(row) -> list[dict]:
    """此地點訓練期車禍型態／事件原因清單（占比＋約略件數）。"""
    y = int(row.get("y_train") or 0)
    if y <= 0 and int(row.get("y_112") or 0) + int(row.get("y_113") or 0) > 0:
        y = int(row.get("y_112") or 0) + int(row.get("y_113") or 0)
    ut = str(row.get("unit_type") or "")
    form = crash_form_breakdown(row)
    form_hint = form["clause"] if form else "碰撞型態資料不足"
    mapping = [
        ("機車相關", "pct_motorcycle", f"機車涉入；{form_hint}"),
        ("汽車相關", "pct_car", "汽車涉入；直行／轉彎動線衝突"),
        ("行人相關", "pct_pedestrian", "行人涉入；穿越動線或停讓不足"),
        ("夜間時段", "pct_night", "夜間發生；視認／照明條件需檢討"),
        ("無號誌情境", "pct_no_signal", "無號誌或號誌管制不足下的路口衝突"),
        ("視距不良", "pct_poor_sight", "肇因類型顯示視距／遮蔽問題"),
        ("雨天", "pct_rain", "雨天濕滑相關"),
    ]
    if form:
        mapping.append(
            (
                f"碰撞型態・{form['top_label']}較多",
                None,
                form["clause"],
            )
        )
    # 路口單元的 pct_intersection≈1 不具解讀價值；路段才列出
    if ut != "intersection":
        mapping.insert(3, ("路口／穿越衝突", "pct_intersection", "事故標註與路口或穿越相關"))

    excess_map: dict[str, float] = {}
    raw_reasons = row.get("reasons")
    if hasattr(raw_reasons, "tolist"):
        raw_reasons = raw_reasons.tolist()
    if isinstance(raw_reasons, list):
        for x in raw_reasons:
            if isinstance(x, dict) and x.get("label") is not None:
                excess_map[str(x.get("label"))] = float(x.get("excess_pp") or 0)

    items: list[dict] = []
    for label, col, hint in mapping:
        if col is None:
            if not form:
                continue
            p = float(form["top_pct"])
        else:
            try:
                p = float(row.get(col) or 0)
            except Exception:
                p = 0.0
        if p < 0.02:
            continue
        approx = int(round(y * p)) if y > 0 else None
        # 對齊 excess 標籤（機車相關偏高 ↔ 機車相關）
        excess_pp = None
        for ek, ev in excess_map.items():
            if label[:2] in ek or ek.startswith(label[:2]):
                excess_pp = ev
                break
        note = hint
        if excess_pp is not None and excess_pp > 0:
            note = f"{hint}；高於全市約 {excess_pp:.1f} 個百分點"
        items.append(
            {
                "label": label,
                "pct": round(p * 100, 1),
                "approx_cases": approx,
                "y_train": y,
                "excess_pp": excess_pp,
                "note": note,
            }
        )
    items.sort(key=lambda x: (-float(x["pct"]), x["label"]))
    # 若仍空，退回 reasons
    if not items and isinstance(raw_reasons, list) and raw_reasons:
        for x in raw_reasons:
            if not isinstance(x, dict):
                continue
            items.append(
                {
                    "label": str(x.get("label") or "型態偏高"),
                    "pct": float(x.get("pct") or 0),
                    "approx_cases": int(round(y * float(x.get("pct") or 0) / 100.0)) if y else None,
                    "y_train": y,
                    "excess_pp": float(x.get("excess_pp") or 0) if x.get("excess_pp") is not None else None,
                    "note": "相對全市偏高之事故型態",
                }
            )
    return items


def _f(x, nd: int = 6) -> float:
    try:
        if x is None or (isinstance(x, float) and np.isnan(x)):
            return 0.0
        return round(float(x), nd)
    except Exception:
        return 0.0


# 訓練期：新模型資料包（含 y_110、y_111）為 110–113 四年；舊算法專案（匯入自有事故或整個縣市）為 112–113 兩年。
# 答案年 114 一年。HSM 要求 N_pred／N_obs 同期間，再年化對齊。
TRAIN_YEARS = 2.0


def is_v2(d) -> bool:
    """新模型資料（四年訓練、每處排序、eb 已年化）；d 可為 DataFrame 或單列。"""
    cols = d.columns if isinstance(d, pd.DataFrame) else (d.index if isinstance(d, pd.Series) else d)
    return "y_110" in cols and "y_111" in cols


def train_years_of(d) -> float:
    return 4.0 if is_v2(d) else TRAIN_YEARS


def train_label_of(d) -> str:
    return "110–113" if is_v2(d) else "112–113"


def train_counts_of(row) -> str:
    """訓練期逐年件數，例：110–113 年 3／4／2／5。"""
    years = ("110", "111", "112", "113") if is_v2(row) else ("112", "113")
    return "／".join(str(int(row.get(f"y_{y}") or 0)) for y in years)


def rank_length(df: pd.DataFrame) -> pd.Series:
    """排序用的分母：新模型比「每處」件數（分母 1），舊專案包比「每公尺」。"""
    if is_v2(df) or "length_m" not in df.columns:
        return pd.Series(1.0, index=df.index)
    return df["length_m"].fillna(1).astype(float).clip(lower=1)


def train_phi() -> float:
    """訓練期 NB 離散參數 φ（來自 capture 產物，預設 0.5）。"""
    try:
        cap = load_bundle()["capture"]
        return float(cap.get("phi_train_only") or 0.5)
    except Exception:
        return 0.5


def attach_hsm_annual_fields(df: pd.DataFrame, phi: float | None = None) -> pd.DataFrame:
    """向量化掛上年化 EB／PSI／Δ（供預算與報表；地圖 r 仍可用儲存混期）。"""
    out = df
    years = train_years_of(df)
    if "mu_nb" not in out.columns:
        return out
    if phi is None:
        phi = 0.5
        try:
            cap_path = None
            from web.cities import city_paths

            cap_path = city_paths()["risk"] / "capture.json"
            if cap_path.exists():
                phi = float(json.loads(cap_path.read_text(encoding="utf-8")).get("phi_train_only") or 0.5)
        except Exception:
            phi = 0.5
    phi = max(float(phi), 1e-9)
    k_hsm = 1.0 / phi
    mu = out["mu_nb"].fillna(0).astype(float)
    if "y_train" in out.columns:
        y_train = out["y_train"].fillna(0).astype(float)
    elif {"y_112", "y_113"}.issubset(out.columns):
        y_train = out["y_112"].fillna(0).astype(float) + out["y_113"].fillna(0).astype(float)
    else:
        y_train = mu * 0.0
    n_pred = mu * years
    w = 1.0 / (1.0 + k_hsm * n_pred)
    eb_hsm = (w * n_pred + (1.0 - w) * y_train) / years
    out = out.copy()
    out["eb_hsm_annual"] = eb_hsm
    if "eb" in out.columns:
        out["psi_legacy"] = out["eb"].fillna(0).astype(float) - mu
    out["psi"] = eb_hsm - mu
    L = rank_length(out)
    out["r_hsm"] = eb_hsm / L
    if "cmf" in out.columns and "p" in out.columns:
        cmf = out["cmf"].astype(float)
        p = out["p"].fillna(0).astype(float)
        out["delta_hsm"] = eb_hsm * p * (1.0 - cmf.fillna(1.0))
        # 無 CMF 時不給正 Δ
        out.loc[cmf.isna(), "delta_hsm"] = 0.0
    elif "delta" in out.columns:
        # 退回：混期 Δ 年化近似 ÷Y
        out["delta_hsm"] = out["delta"].fillna(0).astype(float) / years
    else:
        out["delta_hsm"] = 0.0
    if "delta_severity" in out.columns and "delta" in out.columns:
        d_old = out["delta"].fillna(0).astype(float).to_numpy(dtype=float)
        d_sev = out["delta_severity"].fillna(0).astype(float).to_numpy(dtype=float)
        d_h = out["delta_hsm"].fillna(0).astype(float).to_numpy(dtype=float)
        ratio = np.full(len(out), 1.0 / years, dtype=float)
        ok = d_old > 1e-9
        ratio[ok] = d_h[ok] / d_old[ok]
        out["delta_severity_hsm"] = d_sev * ratio
    return out


@_cached_until_cleared
def transfer_cal_ab() -> tuple[float, float]:
    """112→113 線性校正 (a,b)，無 114 洩漏。失敗則 (0,1)。"""
    try:
        d0 = load_bundle()["df"]
        if "y_112" not in d0.columns or "y_113" not in d0.columns or "mu_nb" not in d0.columns:
            return 0.0, 1.0
        phi = train_phi()
        k_hsm = 1.0 / max(float(phi), 1e-9)
        y112 = d0["y_112"].fillna(0).astype(float)
        y113 = d0["y_113"].fillna(0).astype(float)
        mu0 = d0["mu_nb"].fillna(0).astype(float)
        w1 = 1.0 / (1.0 + k_hsm * mu0)
        eb112 = w1 * mu0 + (1.0 - w1) * y112
        x = eb112.to_numpy(dtype=float)
        y = y113.to_numpy(dtype=float)
        if len(x) < 80 or float(np.var(x)) < 1e-12:
            return 0.0, 1.0
        X = np.column_stack([np.ones(len(x)), x])
        coef, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
        return float(coef[0]), float(coef[1])
    except Exception:
        return 0.0, 1.0


def hsm_eb_annual(
    mu: float,
    y_train: float,
    phi: float,
    *,
    train_years: float = TRAIN_YEARS,
) -> dict:
    """HSM Part C 多期 EB 後年化（對齊單一年答案）。

    N_pred_sum = μ_annual · Y，N_obs = Σy（訓練期合計），
    w = 1/(1+k·ΣN_pred)，N_exp = w·ΣN_pred+(1−w)·N_obs，
    EB_annual = N_exp / Y。
    """
    phi = max(float(phi), 1e-9)
    k_hsm = 1.0 / phi
    mu = float(mu)
    y_train = float(y_train)
    years = max(float(train_years), 1e-9)
    n_pred_sum = mu * years
    w = 1.0 / (1.0 + k_hsm * n_pred_sum)
    n_exp = w * n_pred_sum + (1.0 - w) * y_train
    eb_annual = n_exp / years
    return {
        "phi": phi,
        "k_hsm": k_hsm,
        "train_years": years,
        "n_pred_sum": n_pred_sum,
        "w": w,
        "n_exp_period": n_exp,
        "eb_annual": eb_annual,
    }


def row_formulas(row, *, phi: float | None = None) -> dict:
    """即時代入公式：EB／PSI／r／CMF 預測（高精度小數）。

    HSM Part C：N_expected = w·N_predicted + (1−w)·N_observed，
    w = 1/(1+k·ΣN_predicted)（Σ 跨訓練年）。本專案 NB 以 φ 參數化
    Var≈μ+μ²/φ，故 k=1/φ。年化 EB＝N_exp／訓練年數，對齊答案年 114。
    儲存欄位 `eb` 為舊版「一年 μ＋兩年 y_train」混期值（地圖排序沿用）；
    真實預測誤差請看 `eb_hsm_annual`。
    CMF：若僅適用占比 p 的事故型態 → μ_after = EB·(1−p+p·CMF)。
    PSI（excess）= N_expected − N_predicted（年化：EB_annual − μ）。
    """
    if phi is None:
        phi = train_phi()
    phi = max(float(phi), 1e-9)
    years, v2 = train_years_of(row), is_v2(row)
    k_hsm = 1.0 / phi  # HSM overdispersion k
    mu = _f(row.get("mu_nb"), 6)
    y_train = _f(row.get("y_train") or (int(row.get("y_112") or 0) + int(row.get("y_113") or 0)), 4)
    L = max(_f(row.get("length_m"), 4), 1.0)
    L_rank = 1.0 if v2 else L
    # 舊版混期（與儲存 eb 一致，供驗算）
    w_legacy = 1.0 / (1.0 + k_hsm * mu)
    eb_legacy = w_legacy * mu + (1.0 - w_legacy) * y_train
    # HSM 正確：兩年 ΣN_pred 後年化
    hsm = hsm_eb_annual(mu, y_train, phi, train_years=years)
    w = float(hsm["w"])
    eb_hsm = float(hsm["eb_annual"])
    if v2:  # 新模型的儲存 EB 就是年化值，沒有混期問題
        w_legacy, eb_legacy = w, eb_hsm
    eb_stored = _f(row.get("eb"), 6)
    # 地圖／排序仍用儲存 EB；同時回傳 HSM 年化
    eb = eb_stored if eb_stored > 0 else _f(eb_legacy, 6)
    psi = _f(eb_hsm - mu, 6)
    r = _f(eb / L_rank, 8)
    r_hsm = _f(eb_hsm / L_rank, 8)
    cmf = row.get("cmf")
    p = _f(row.get("p"), 6)
    try:
        cmf_f = float(cmf) if cmf is not None and pd.notna(cmf) else None
    except Exception:
        cmf_f = None
    # 轉移校正參數（112→113 擬合；無 114 洩漏）。失敗則 identity。
    a_cal, b_cal = transfer_cal_ab()
    eb_cal = max(a_cal + b_cal * eb_hsm, 0.0)
    if cmf_f is not None:
        mu_after_live = eb_hsm * (1.0 - p + p * cmf_f)
        mu_after_cal = eb_cal * (1.0 - p + p * cmf_f)
    else:
        mu_after_live = eb_hsm
        mu_after_cal = eb_cal
    mu_after_stored = _f(row.get("mu_after"), 6)
    # 計數／降幅一律用年化 HSM（勿用混期儲存 μ_after，否則 Δ 可能變負）
    mu_after = _f(mu_after_live, 6)
    delta = _f(eb_hsm - mu_after, 6)
    delta_cal = _f(eb_cal - mu_after_cal, 6)
    return {
        "phi": _f(phi, 6),
        "k_hsm": _f(k_hsm, 6),
        "train_years": years,
        "mu_nb": mu,
        "y_train": y_train,
        "length_m": L,
        "w": _f(w, 6),
        "w_legacy": _f(w_legacy, 6),
        "eb": _f(eb, 6),
        "eb_live": _f(eb_legacy, 6),
        "eb_hsm_annual": _f(eb_hsm, 6),
        "eb_transfer_cal": _f(eb_cal, 6),
        "cal_intercept": _f(a_cal, 4),
        "cal_slope": _f(b_cal, 4),
        "eb_abs_err": _f(abs(eb - eb_legacy), 9),
        "eb_hsm_vs_stored": _f(abs(eb - eb_hsm), 6),
        "psi": psi,
        "r": r,
        "r_hsm": r_hsm,
        "cmf": _f(cmf_f, 4) if cmf_f is not None else None,
        "p_applicable": p,
        "mu_after": mu_after,
        "mu_after_live": mu_after,
        "mu_after_stored_legacy": _f(mu_after_stored, 6),
        "mu_after_transfer_cal": _f(mu_after_cal, 6),
        "delta": delta,
        "delta_transfer_cal": delta_cal,
        "formulas": {
            # 相容鍵「EB」：給 improve_text／UI 使用（年化 HSM）
            "EB": (
                f"EB_annual = [w·(μ·Y)+(1−w)·y_train]/Y = {eb_hsm:.4f}"
                + (f"（Y={years:.0f}；w={w:.4f}）" if v2 else
                   f"（Y={years:.0f}；w={w:.4f}；儲存混期 EB={eb:.4f}；轉移校正={eb_cal:.4f}）")
            ),
            "EB_HSM": (
                f"N_exp=w·(μ·Y)+(1−w)·y_train；Y={years:.0f}；"
                f"w=1/(1+k·μY)={w:.4f}；EB_annual=N_exp/Y={eb_hsm:.4f}"
            ),
            "EB_legacy_stored": "新模型無混期值；儲存 EB＝年化 EB。" if v2 else (
                f"儲存 EB（混期）= w_leg·μ+(1−w_leg)·y_train = "
                f"{w_legacy:.4f}·{mu:.4f}+{1 - w_legacy:.4f}·{y_train:.2f} = {eb:.4f}"
            ),
            "EB_transfer_cal": (
                f"EB_cal = a+b·EB_annual = {a_cal:.4f}+{b_cal:.4f}·{eb_hsm:.4f} = {eb_cal:.4f}"
                f"（a,b 由 112→113 擬合，無 114 洩漏）"
            ),
            "w": (
                f"w = 1/(1+k·μ·Y) = 1/(1+{k_hsm:.4f}·{mu:.4f}·{years:.0f}) = {w:.4f}"
                f"（HSM；k=1/φ，φ={phi:.4f}）"
            ),
            "PSI": f"PSI = EB_annual − μ = {eb_hsm:.4f} − {mu:.4f} = {psi:.4f}",
            "r": f"r = EB_annual（每處每年期望件數，不除以路長）= {r:.4f}" if v2 else f"r_map = EB_stored / L = {eb:.4f} / {L:.2f} = {r:.6f}；r_hsm={r_hsm:.6f}",
            "CMF": (
                f"μ_after = EB_annual·(1−p+p·CMF) = {eb_hsm:.4f}·(1−{p:.4f}+{p:.4f}·{cmf_f:.3f}) = {mu_after:.4f}"
                if cmf_f is not None
                else f"μ_after = {mu_after:.4f}（無 CMF 時沿用期望）"
            ),
            "delta": f"Δ = EB_annual − μ_after = {eb_hsm:.4f} − {mu_after:.4f} = {delta:.4f}",
            "delta_cal": (
                f"Δ_cal = EB_cal − μ_after_cal = {eb_cal:.4f} − {mu_after_cal:.4f} = {delta_cal:.4f}"
            ),
        },
        "refs": {
            "HSM_EB": "HSM Part C：N_expected=w·ΣN_predicted+(1−w)·N_observed；w=1/(1+k·ΣN_predicted)；年化÷Y",
            "PSI": "本系統：PSI＝EB_hsm_annual−μ（expected−SPF predicted）；非觀測殘差 y/Y−EB。排序與 r_hsm 高度重疊。",
            "CMF": "Clearinghouse：N_after=N_before×CMF；型態適用時只套用占比 p",
        },
        "computed_at": "live",
    }


def formula_audit(sample_n: int = 500) -> dict:
    """全表／抽樣核對儲存 EB、μ_after 與 HSM 即時公式是否一致。"""
    df = load_bundle()["df"]
    phi = train_phi()
    v2, label = is_v2(df), train_label_of(df)
    if len(df) > sample_n:
        sample = df.sample(n=sample_n, random_state=42)
    else:
        sample = df
    errs_eb = []
    errs_after_legacy = []
    errs_after_hsm_vs_stored = []
    errs_psi = []
    for _, row in sample.iterrows():
        fx = row_formulas(row, phi=phi)
        errs_eb.append(abs(float(row.get("eb") or 0) - fx["eb_live"]))
        if fx["cmf"] is not None:
            # 儲存 μ_after 應對齊混期 EB；與年化 live 的差屬已知尺度問題（已改報表用年化）
            p = float(fx["p_applicable"] or 0)
            cmf_f = float(fx["cmf"])
            mu_after_legacy = float(fx["eb_live"]) * (1.0 - p + p * cmf_f)
            errs_after_legacy.append(abs(float(row.get("mu_after") or 0) - mu_after_legacy))
            errs_after_hsm_vs_stored.append(
                abs(float(row.get("mu_after") or 0) - float(fx["mu_after_live"]))
            )
        # PSI 現況欄位應對齊年化：PSI = EB_annual − μ
        mu = float(row.get("mu_nb") or 0)
        psi_stored = float(row.get("psi") or 0)
        errs_psi.append(abs(psi_stored - float(fx["psi"])))
    psi_max = float(max(errs_psi) if errs_psi else 0)
    eb_max = float(max(errs_eb) if errs_eb else 0)
    audit = {
        "n_checked": int(len(sample)),
        "n_total": int(len(df)),
        "phi": phi,
        "k_hsm": 1.0 / max(phi, 1e-9),
        "eb_max_abs_err": round(eb_max, 9),
        "eb_mean_abs_err": round(float(np.mean(errs_eb) if errs_eb else 0), 9),
        "psi_max_abs_err": round(psi_max, 9),
        "mu_after_legacy_max_abs_err": round(
            float(max(errs_after_legacy) if errs_after_legacy else 0), 9
        ),
        "mu_after_hsm_vs_stored_mean_abs": round(
            float(np.mean(errs_after_hsm_vs_stored) if errs_after_hsm_vs_stored else 0), 4
        ),
        "mu_after_n": int(len(errs_after_legacy)),
        "ok": bool(eb_max < 1e-5 and psi_max < 1e-5),
        "period_note": "儲存 eb／μ_after／Δ 都是年化值。" if v2 else (
            "儲存 eb／μ_after 對齊舊混期；psi／delta_hsm 已改年化。"
            "mu_after_hsm_vs_stored_mean_abs 大屬預期（尺度差），非公式算錯。"
        ),
        "train_years": train_years_of(df),
        "data_prep": {
            "n_segments": int(len(df)),
            "y_train_mismatch": int(
                (df["y_train"].fillna(0) - df[[c for c in ("y_110", "y_111", "y_112", "y_113") if c in df.columns]].fillna(0).sum(axis=1)).abs().gt(0.01).sum()
            )
            if {"y_train", "y_112", "y_113"}.issubset(df.columns)
            else None,
            "length_nonpositive": int((df["length_m"].fillna(0) <= 0).sum()) if "length_m" in df.columns else None,
            "cmf_missing": int(df["cmf"].isna().sum()) if "cmf" in df.columns else None,
            "recommend_n": int(df["recommend"].fillna(False).sum()) if "recommend" in df.columns else None,
            "pct_pedestrian_nonzero": int((df["pct_pedestrian"].fillna(0) > 0).sum())
            if "pct_pedestrian" in df.columns
            else None,
            "pct_poor_sight_nonzero": int((df["pct_poor_sight"].fillna(0) > 0).sum())
            if "pct_poor_sight" in df.columns
            else None,
            "freeway_recommend_n": int(
                (
                    (df["road_class"].astype(str) == "快速／聯外")
                    & df["recommend"].fillna(False).astype(bool)
                ).sum()
            )
            if {"road_class", "recommend"}.issubset(df.columns)
            else None,
            "intersection_length_proxy_m": 50.0
            if "unit_type" in df.columns
            and "length_m" in df.columns
            and (df.loc[df["unit_type"].astype(str) == "intersection", "length_m"].fillna(0) == 50).all()
            else None,
            "intersection_n": int((df["unit_type"].astype(str) == "intersection").sum())
            if "unit_type" in df.columns
            else None,
            "leakage_note": f"特徵／排序僅用 {label}；y_114 只作答案年驗證；y_114_f 複本已丟棄",
            "length_note": "排序用每處期望件數，不除以路長；路長只用來揭露前 10% 的路長占比。" if v2 else (
                "路口單元 length_m 固定 50m 代理（非實測幾何），r=EB/L 於路口為相對排序用；"
                "路段用 OSM 路長。"
            ),
            "psi_scale": "hsm_annual",
            "delta_scale": "hsm_annual",
            "has_aadt": False,
            "pct_night_gt0_share": round(float((df["pct_night"].fillna(0) > 0).mean()), 4)
            if "pct_night" in df.columns
            else None,
            "pct_rain_gt0_share": round(float((df["pct_rain"].fillna(0) > 0).mean()), 4)
            if "pct_rain" in df.columns
            else None,
            "sparse_feature_note": (
                "夜間／雨占比多數為 0（僅事故組成有紀錄時>0），非氣象站全時曝露。"
            ),
        },
        "literature": {
            "HSM_EB": "w=1/(1+k·μ·Y)；年化 EB=N_exp/Y；本專案 k=1/φ，Y=" + f"{train_years_of(df):.0f}",
            "PSI": "PSI=EB_annual−μ＝HSM Part B Excess Expected with EB",
            "CMF_typed": "μ_after=EB_annual·(1−p+p·CMF)",
            "IOT_ref": "運研所混合車流／分流式指向線試辦相關事故約降 58%（示意對照，非直接代入 CMF）",
            "CMF_moto_note": (
                "機車待轉／左轉動線 CMF=0.75 為保守示意；"
                "Clearinghouse 左轉保護時相相關約 0.72–0.86（總事故／左轉事故，非機車專屬），"
                "故不以更高降幅虛抬 Δ。"
            ),
            "CMF_signal_note": (
                "新設號誌／停讓 CMF≈0.78 為市區示意；"
                "Clearinghouse 新設號誌／停標相關常見約 0.7–0.9（視設施與嚴重度），"
                "本專案取偏保守並乘適用占比 p。"
            ),
            "CMF_ped_note": (
                "行人停讓線／行人時相 CMF 示意約 0.7–0.8 但 p 常偏低（型態占比小），"
                "有效降幅＝p·(1−CMF) 不宜過度解讀。"
            ),
            "disclaimer": "CMF 非臺南前後校正；僅供排序與量級溝通。",
            "HSM_C_x": (
                "Part C：C_x=ΣN_obs/ΣN_pred（設施分開）；建議乘回 SPF。"
                "本專案揭露 C_x 但不乘回 μ；地方適配改 EB 轉移校正。"
            ),
        },
        "source": "live_audit",
    }
    try:
        (RISK / "formula_audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass
    return audit


def _top_weight(score: pd.Series, n: int) -> np.ndarray:
    """各單元進入前 n 名的機率；同分平均分攤名額，結果不受檔案順序影響。"""
    v = np.round(score.fillna(0).to_numpy(dtype=float), 12)
    cut = np.sort(v)[::-1][min(n, len(v)) - 1]
    above, tie = v > cut, v == cut
    return above + tie * (n - above.sum()) / tie.sum()


def _capture_at(score: pd.Series, y: pd.Series, pct: float) -> dict:
    n = max(1, int(np.ceil(pct * len(score))))
    total = float(y.sum())
    hit = float((_top_weight(score, n) * y.to_numpy(dtype=float)).sum())
    return {
        "capture": hit / max(total, 1.0),
        "n_units": n,
        "captured_cases": hit,
        "total_cases": total,
    }


def _coverage_length(df: pd.DataFrame, score: pd.Series, pct: float) -> float:
    n = max(1, int(np.ceil(pct * len(score))))
    L = df["length_m"].fillna(1).astype(float).clip(lower=1) if "length_m" in df.columns else pd.Series(1.0, index=df.index)
    return float((_top_weight(score, n) * L.to_numpy()).sum() / max(float(L.sum()), 1.0))


def _finite(x, nd: int = 4):
    """JSON 安全小數：NaN／Inf → None（orjson／FastAPI 會因 NaN 回 500）。"""
    try:
        v = float(x)
    except Exception:
        return None
    if not np.isfinite(v):
        return None
    return round(v, nd)


def _count_metrics(y_true: pd.Series, y_pred: pd.Series) -> dict:
    yt = np.asarray(y_true.fillna(0).astype(float))
    yp = np.asarray(y_pred.fillna(0).astype(float).clip(lower=1e-9))
    mae = float(np.mean(np.abs(yt - yp)))
    rmse = float(np.sqrt(np.mean((yt - yp) ** 2)))
    # Poisson deviance ≈ 2 Σ [y ln(y/μ) − (y−μ)]；僅 y>0 項取 log
    ratio = np.zeros_like(yt, dtype=float)
    pos = yt > 0
    ratio[pos] = yt[pos] * np.log(yt[pos] / yp[pos])
    dev = float(2.0 * np.mean(ratio - (yt - yp)))
    return {
        "MAE": round(mae, 6),
        "RMSE": round(rmse, 6),
        "poisson_deviance": round(dev, 6),
    }


def _json_safe(o):
    """NaN／inf → None：小行政區或答案年全為 0 時相關係數無定義，直接輸出會讓 API 500。"""
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, (float, np.floating)) and not np.isfinite(o):
        return None
    return o


@_cached_until_cleared
def live_eval_pack() -> dict:
    """由目前資料即時重算 Capture／敏感度／計數誤差（非靜態 JSON 複寫）。"""
    return _json_safe(_compute_eval_pack())


def _compute_eval_pack() -> dict:
    b = load_bundle()
    df = b["df"].copy()
    L = rank_length(df)
    years, v2, label = train_years_of(df), is_v2(df), train_label_of(df)
    y114 = df["y_114"].fillna(0).astype(float) if "y_114" in df.columns else pd.Series(0.0, index=df.index)
    r = df["r"].fillna(0).astype(float) if "r" in df.columns else (df["eb"].fillna(0) / L)
    hotspot_112 = (df["y_112"].fillna(0).astype(float) / L) if "y_112" in df.columns else r * 0
    hotspot_113 = (df["y_113"].fillna(0).astype(float) / L) if "y_113" in df.columns else r * 0
    pure_model = (df["mu_nb"].fillna(0).astype(float) / L) if "mu_nb" in df.columns else r * 0
    y_train = df["y_train"].fillna(0).astype(float) if "y_train" in df.columns else (
        df["y_112"].fillna(0).astype(float) + df["y_113"].fillna(0).astype(float)
        if "y_112" in df.columns
        else r * 0
    )
    pure_history = y_train / L
    phi = float(b["capture"].get("phi_train_only") or 0.5)
    capture: dict = {
        "model_used": b["capture"].get("model_used", "nb+eb"),
        "phi_train_only": phi,
        "n_segments": int(len(df)),
        "source": "live_recompute",
        "disclaimer": b["capture"].get(
            "disclaimer",
            "Capture 不是分類準確率，而是前 k% 排序能捕捉多少答案年事故。",
        ),
    }
    rng = np.random.default_rng(42)
    for pct in (0.10, 0.20, 0.30):
        key = int(pct * 100)
        cm = _capture_at(r, y114, pct)
        capture[f"Capture_model_{key}pct"] = round(cm["capture"], 6)
        capture[f"Capture_model_{key}pct_cases"] = round(cm["captured_cases"], 2)
        capture[f"Capture_hotspot112_{key}pct"] = round(_capture_at(hotspot_112, y114, pct)["capture"], 6)
        capture[f"Capture_hotspot113_{key}pct"] = round(_capture_at(hotspot_113, y114, pct)["capture"], 6)
        capture[f"Capture_pure_model_{key}pct"] = round(_capture_at(pure_model, y114, pct)["capture"], 6)
        capture[f"Capture_pure_history_{key}pct"] = round(_capture_at(pure_history, y114, pct)["capture"], 6)
        rand_caps = []
        n_u = max(1, int(np.ceil(pct * len(df))))
        for _ in range(40):
            idx = rng.choice(df.index, size=n_u, replace=False)
            rand_caps.append(float(y114.loc[idx].sum() / max(float(y114.sum()), 1.0)))
        capture[f"Capture_random_{key}pct_mean"] = round(float(np.mean(rand_caps)), 6)
        capture[f"length_coverage_model_{key}pct"] = round(_coverage_length(df, r, pct), 6)
        capture[f"n_units_{key}pct"] = cm["n_units"]
        capture[f"y114_total"] = round(cm["total_cases"], 2)

    sensitivity = {
        "at_10pct": {
            "EB_r": capture["Capture_model_10pct"],
            "hotspot_112": capture["Capture_hotspot112_10pct"],
            "hotspot_113": capture["Capture_hotspot113_10pct"],
            "pure_model": capture["Capture_pure_model_10pct"],
            "pure_history": capture["Capture_pure_history_10pct"],
            "random": capture["Capture_random_10pct_mean"],
        },
        "note": "即時重算：比較 112／113 熱點、純模型、純歷史、EB 與隨機的 Capture@10%；皆以 114 為答案。",
        "source": "live_recompute",
    }
    lgbm_m: dict = {}
    if "mu_lgbm" in df.columns:
        lgbm_m = _count_metrics(y114, df["mu_lgbm"])
    elif (RISK / "model_metrics.json").exists():
        try:
            lgbm_m = json.loads((RISK / "model_metrics.json").read_text(encoding="utf-8")).get(
                "lgbm_vs_y114"
            ) or {}
        except Exception:
            lgbm_m = {}
    # HSM 年化 EB（修正「一年 μ＋兩年觀測」混期）；地圖排序仍用儲存 eb／r
    if "mu_nb" in df.columns:
        mu_s = df["mu_nb"].fillna(0).astype(float)
        yt_s = y_train.astype(float)
        n_pred = mu_s * years
        w_h = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * n_pred)
        eb_hsm = (w_h * n_pred + (1.0 - w_h) * yt_s) / years
    else:
        eb_hsm = (df["eb"].fillna(0).astype(float) / years) if "eb" in df.columns else y114 * 0
    r_hsm = eb_hsm / L
    metrics = {
        "nb_vs_y114": _count_metrics(y114, df["mu_nb"]) if "mu_nb" in df.columns else {},
        "eb_legacy_vs_y114": _count_metrics(y114, df["eb"]) if "eb" in df.columns else {},
        "eb_vs_y114": _count_metrics(y114, eb_hsm),
        "lgbm_vs_y114": lgbm_m,
        "note": (
            "計數誤差對答案年 114（一年）。eb_vs_y114＝HSM 多期後年化；"
            + ("" if v2 else "eb_legacy_vs_y114＝舊儲存混期 EB（一年μ＋兩年y_train）。")
            + "不以 R² 為主。"
        ),
        "source": "live_recompute",
        "phi_train_only": phi,
        "train_years": years,
        "formulas": {
            "EB": "N_exp=w·(μ·Y)+(1−w)·y_train；w=1/(1+k·μ·Y)；EB_annual=N_exp/Y；Y=" + f"{years:.0f}",
            "EB_legacy": "新模型無混期值" if v2 else "舊：EB=w·μ+(1−w)·y_train（μ一年、y_train兩年，混期）",
            "PSI": "PSI = EB_annual − μ（excess expected）",
            "r": "r = EB_annual（每處每年期望件數，不除以路長）" if v2 else "r_map = EB_legacy / length_m；r_hsm = EB_annual / length_m",
            "Capture@k": "Capture@k = Σ y_114(前 k% by score) / Σ y_114",
            "CMF": "μ_after = EB_annual·(1−p+p·CMF)（型態適用占比 p）",
            "C_x": "C_x=ΣN_obs/ΣN_pred（設施）；μ_cal=μ·C_x（反事實；上線未乘）",
        },
        "k_hsm": 1.0 / max(phi, 1e-9),
        "period_note": (
            "HSM Part C：N_predicted 與 N_observed 須同為訓練期合計（或皆年化）。"
            f"本專案訓練 {label}（Y={years:.0f}）、答案 114（一年）；真實預測誤差用年化 EB。"
        ),
        "length_proxy_note": "排序用每處期望件數，不除以路長，路口 50m 代理長度不影響名次。" if v2 else (
            "路口 length_m=50m 代理（非實測）；r=EB/L 路口間可相對比較，"
            "跨路口／路段混比時解讀需保守。"
        ),
    }
    # HSM 年化排序的 Capture（與地圖 legacy r 對照）
    for pct in (0.10, 0.20, 0.30):
        key = int(pct * 100)
        cm_h = _capture_at(r_hsm, y114, pct)
        metrics[f"Capture_hsm_annual_{key}pct"] = round(cm_h["capture"], 6)
        metrics[f"Capture_hsm_annual_{key}pct_cases"] = round(cm_h["captured_cases"], 2)
    # 真實預測量化：依 HSM 年化 EB 十分位對答案年 114（校正曲線）
    try:
        tmp = pd.DataFrame({"eb_hsm": eb_hsm.astype(float), "y_114": y114.astype(float)})
        if "eb" in df.columns:
            tmp["eb_legacy"] = df["eb"].fillna(0).astype(float)
        if "name" in df.columns:
            tmp["name"] = df["name"].astype(str)
        for c in ("junction_name", "unit_type"):
            if c in df.columns:
                tmp[c] = df[c].astype(str)
        if "segment_id" in df.columns:
            tmp["segment_id"] = df["segment_id"].astype(str)
        if "road_class" in df.columns:
            tmp["road_class"] = df["road_class"].astype(str)
        if "y_train" in df.columns:
            tmp["y_train"] = df["y_train"].fillna(0).astype(float)
        tmp["resid"] = tmp["y_114"] - tmp["eb_hsm"]
        tmp["decile"] = pd.qcut(tmp["eb_hsm"].rank(method="first"), 10, labels=False) + 1
        cal = []
        for d, g in tmp.groupby("decile"):
            cal.append(
                {
                    "decile": int(d),
                    "n": int(len(g)),
                    "eb_mean": round(float(g["eb_hsm"].mean()), 4),
                    "eb_legacy_mean": round(float(g["eb_legacy"].mean()), 4) if "eb_legacy" in g else None,
                    "y114_mean": round(float(g["y_114"].mean()), 4),
                }
            )
        metrics["calibration_by_eb_decile"] = cal
        metrics["calibration_note"] = (
            "HSM 年化 EB 十分位平均 vs 114 年均件數（越高分位應越高）；"
            "eb_legacy_mean 為舊混期儲存值對照。"
        )
        # Spearman：EB 與 114 排序相關（真實預測可分性）
        try:
            from scipy.stats import spearmanr

            rho, pval = spearmanr(tmp["eb_hsm"], tmp["y_114"])
            metrics["spearman_eb_y114"] = {
                "rho": round(float(rho), 6),
                "pvalue": float(pval),
            }
        except Exception:
            # 無 scipy 時用秩相關手算
            rb = tmp["eb_hsm"].rank()
            ry = tmp["y_114"].rank()
            rho = float(np.corrcoef(rb, ry)[0, 1])
            metrics["spearman_eb_y114"] = {"rho": round(rho, 6), "pvalue": None}
        # 最大低估（答案年遠高於年化 EB）：誠實揭露限制，如高快速路突變
        under = tmp.nlargest(8, "resid")
        metrics["top_underpredictions"] = [
            {
                "segment_id": str(r.get("segment_id") or ""),
                "name": place_label(r),
                "road_class": str(r.get("road_class") or ""),
                "y_train": float(r.get("y_train") or 0),
                "y_114": float(r["y_114"]),
                "eb": round(float(r["eb_hsm"]), 4),
                "eb_legacy": round(float(r.get("eb_legacy") or 0), 4),
                "resid": round(float(r["resid"]), 4),
            }
            for _, r in under.iterrows()
        ]
        metrics["underprediction_note"] = (
            "殘差=y_114−EB_annual；最大低估常見於訓練期近零、答案年突增（如高快速路），"
            "樣本不足單元本就不解讀工法。"
        )
        # 高估／假陽性：年化 EB 高但答案年 0（網路篩選常見，需現場複核）
        q95 = float(tmp["eb_hsm"].quantile(0.95))
        over = tmp[(tmp["eb_hsm"] >= q95) & (tmp["y_114"] <= 0)].nlargest(8, "eb_hsm")
        metrics["top_overpredictions"] = [
            {
                "segment_id": str(r.get("segment_id") or ""),
                "name": place_label(r),
                "road_class": str(r.get("road_class") or ""),
                "y_train": float(r.get("y_train") or 0),
                "y_114": float(r["y_114"]),
                "eb": round(float(r["eb_hsm"]), 4),
                "eb_legacy": round(float(r.get("eb_legacy") or 0), 4),
                "resid": round(float(r["resid"]), 4),
            }
            for _, r in over.iterrows()
        ]
        metrics["overprediction_n_top5pct_zero114"] = int(
            len(tmp[(tmp["eb_hsm"] >= q95) & (tmp["y_114"] <= 0)])
        )
        metrics["overprediction_note"] = (
            "年化 EB 前 5% 且 114=0 的單元數；HSM 網路篩選亦有假陽性，需現場複核而非自動施工。"
        )
        # AccHR@k／precision@k：前 k% 風險點中，答案年實際有事故的比例（互補 Capture）
        achr = {}
        for pct in (0.10, 0.20, 0.30):
            n_u = max(1, int(np.ceil(pct * len(tmp))))
            top_idx = tmp["eb_hsm"].nlargest(n_u).index
            hit_sites = int((tmp.loc[top_idx, "y_114"] > 0).sum())
            achr[f"AccHR_{int(pct*100)}pct"] = {
                "rate": round(hit_sites / n_u, 6),
                "hits": hit_sites,
                "n_units": n_u,
            }
        metrics["AccHR_by_eb"] = achr
        metrics["AccHR_note"] = (
            "AccHR@k＝前 k%（依 HSM 年化 EB）中答案年 y_114>0 的單元占比；"
            "與 Capture（抓到多少事故件數）互補。參考 Open Road Risk AccHR@k。"
        )
        # HSM 網路篩選：PSI（excess expected）與 r=EB/L 對照（地圖仍用 legacy；年化見 r_hsm）
        psi = (
            (eb_hsm - df["mu_nb"].fillna(0).astype(float))
            if "mu_nb" in df.columns
            else tmp["eb_hsm"] * 0
        )
        n10 = max(1, int(np.ceil(0.10 * len(df))))
        top_r = set(r_hsm.fillna(0).nlargest(n10).index)
        top_psi = set(psi.fillna(0).nlargest(n10).index)
        cap_psi = _capture_at(psi, y114, 0.10)
        cap_rh = _capture_at(r_hsm, y114, 0.10)
        metrics["screening_compare"] = {
            "Capture_r_10pct": round(cap_rh["capture"], 6),
            "Capture_r_legacy_map_10pct": capture.get("Capture_model_10pct"),
            "Capture_PSI_10pct": round(cap_psi["capture"], 6),
            "Capture_PSI_10pct_cases": round(cap_psi["captured_cases"], 2),
            "overlap_r_psi_10pct": round(len(top_r & top_psi) / n10, 6),
            "top_r_median_length_m": round(float(df.loc[list(top_r), "length_m"].median()), 2)
            if "length_m" in df.columns
            else None,
            "all_median_length_m": round(float(df["length_m"].median()), 2) if "length_m" in df.columns else None,
            "score": "r_hsm=EB_annual/L；PSI=EB_annual−μ",
        }
        metrics["screening_note"] = (
            "r＝年化 EB（新模型比每處，舊算法專案比每公尺）。"
            "HSM Part B 推 Excess Expected（PSI）；兩者@10% 重疊高則篩選穩定。"
        )
        # 市區適用範圍：PSI vs r 篩選對照（排除高快速；PSI 用年化）
        if "road_class" in df.columns:
            urban = df[df["road_class"].astype(str) != "快速／聯外"]
            if len(urban) >= 80 and "mu_nb" in urban.columns:
                y_u = urban["y_114"].fillna(0).astype(float)
                r_u = (
                    eb_hsm.loc[urban.index] / L.loc[urban.index]
                    if len(eb_hsm)
                    else urban["r"].fillna(0).astype(float)
                )
                psi_u = eb_hsm.loc[urban.index] - urban["mu_nb"].fillna(0).astype(float)
                n10u = max(1, int(np.ceil(0.10 * len(urban))))
                top_ru = set(r_u.nlargest(n10u).index)
                top_psiu = set(psi_u.nlargest(n10u).index)
                cap_ru = _capture_at(r_u, y_u, 0.10)
                cap_psiu = _capture_at(psi_u, y_u, 0.10)
                y0_u = (
                    urban["y_train"].fillna(0).astype(float) <= 0
                    if "y_train" in urban.columns
                    else pd.Series(False, index=urban.index)
                )
                metrics["urban_screening_compare"] = {
                    "n": int(len(urban)),
                    "Capture_r_hsm_10pct": round(cap_ru["capture"], 6),
                    "Capture_r_10pct": round(cap_ru["capture"], 6),
                    "Capture_PSI_10pct": round(cap_psiu["capture"], 6),
                    "overlap_r_psi_10pct": round(len(top_ru & top_psiu) / n10u, 6),
                    "psi_positive_n": int((psi_u > 0).sum()),
                    "psi_positive_share": round(float((psi_u > 0).mean()), 6),
                    "psi_positive_among_y_pos": round(
                        float((psi_u.loc[~y0_u] > 0).mean()), 4
                    )
                    if int((~y0_u).sum())
                    else None,
                    "y0_n": int(y0_u.sum()),
                    "note": (
                        "排除快速／聯外；PSI=EB_annual−μ。"
                        "訓練期 0 件單元 EB=w·μ<μ → PSI≤0（非無風險，而是無超額）。"
                        "HSM Excess Expected 著重 PSI>0 改善潛力。"
                    ),
                }
                metrics["psi_zero_history_honesty"] = {
                    "y0_n": int((y_train <= 0).sum()),
                    "y0_psi_nonpositive_share": 1.0,
                    "y_pos_psi_positive_share": round(
                        float((psi.loc[y_train > 0] > 0).mean()), 4
                    )
                    if int((y_train > 0).sum())
                    else None,
                    "note": (
                        "年化 EB 下，零歷史點 PSI 恆≤0；篩選改善潛力應看有觀測且 PSI>0。"
                    ),
                }
        # HSM：路口／路段宜分開篩選；分設施 Capture 用年化 r_hsm
        by_facility = {}
        if "unit_type" in df.columns:
            for ut, label in (("intersection", "intersection"), ("segment", "segment")):
                sub = df[df["unit_type"].astype(str) == ut]
                if len(sub) < 20:
                    continue
                y_ut = sub["y_114"].fillna(0).astype(float) if "y_114" in sub.columns else pd.Series(0.0, index=sub.index)
                score_ut = r_hsm.loc[sub.index]
                cm_ut = _capture_at(score_ut, y_ut, 0.10)
                by_facility[label] = {
                    "n": int(len(sub)),
                    "y114_total": round(float(y_ut.sum()), 2),
                    "Capture_r_10pct": round(cm_ut["capture"], 6),
                    "Capture_r_10pct_cases": round(cm_ut["captured_cases"], 2),
                    "n_units_10pct": cm_ut["n_units"],
                    "score": "r_hsm",
                }
        metrics["Capture_by_facility"] = by_facility
        metrics["facility_note"] = (
            "HSM／各州實務常將路口與路段分開網路篩選；"
            "分設施 Capture@10%（r_hsm）通常低於混池整體值，屬正常。"
        )
        # 嚴重度質量 Capture（本專案 severity≈受傷+10×死亡，非完整 EPDO 社會成本）
        if "severity_114" in df.columns:
            sev = df["severity_114"].fillna(0).astype(float)
            n_u = max(1, int(np.ceil(0.10 * len(df))))
            top_idx = r_hsm.fillna(0).nlargest(n_u).index
            sev_total = float(sev.sum())
            sev_hit = float(sev.loc[top_idx].sum())
            metrics["severity_Capture_r_10pct"] = {
                "rate": round(sev_hit / max(sev_total, 1.0), 6),
                "captured": round(sev_hit, 2),
                "total": round(sev_total, 2),
                "n_units": n_u,
                "score": "r_hsm",
            }
            metrics["severity_note"] = (
                "嚴重度 Capture@10%＝前10%（r_hsm）涵蓋多少答案年嚴重度質量；"
                "severity≈受傷+10×死亡（非 HSM 完整 EPDO 社會成本權重）。"
            )
        # 道路等級分層 Capture（誠實揭露快速路等弱勢群；r_hsm）
        by_class = {}
        if "road_class" in df.columns:
            for rc, sub in df.groupby(df["road_class"].astype(str)):
                if len(sub) < 80:
                    continue
                y_c = sub["y_114"].fillna(0).astype(float)
                s_c = r_hsm.loc[sub.index]
                cm_c = _capture_at(s_c, y_c, 0.10)
                by_class[str(rc)] = {
                    "n": int(len(sub)),
                    "y114_total": round(float(y_c.sum()), 2),
                    "Capture_r_10pct": round(cm_c["capture"], 6),
                }
        metrics["Capture_by_road_class"] = by_class
        # 高快速／聯外：HSM 需獨立 freeway SPF；混入市區模型時預測偏弱
        if "road_class" in df.columns:
            fw = df[df["road_class"].astype(str) == "快速／聯外"]
            if len(fw):
                metrics["freeway_limitation"] = {
                    "n": int(len(fw)),
                    "sample_insufficient_n": int((fw.get("sample_insufficient", 0).fillna(0).astype(int) == 1).sum())
                    if "sample_insufficient" in fw.columns
                    else None,
                    "recommend_n": int(fw["recommend"].fillna(False).sum()) if "recommend" in fw.columns else None,
                    "Capture_r_10pct": (by_class.get("快速／聯外") or {}).get("Capture_r_10pct"),
                    "y114_total": (by_class.get("快速／聯外") or {}).get("y114_total"),
                    "note": (
                        "HSM／NCHRP 高快速與交流道應使用獨立 SPF，不宜與市區幹道混池；"
                        "本專案以永康市區為主，快速／聯外 Capture 偏弱屬已知限制，多數樣本不足不解讀工法。"
                    ),
                }
                # 市區（排除高快速）Capture：更貼近本專案適用範圍的真實預測力（r_hsm）
                urban = df[df["road_class"].astype(str) != "快速／聯外"]
                if len(urban) >= 80:
                    cm_u = _capture_at(r_hsm.loc[urban.index], urban["y_114"].fillna(0).astype(float), 0.10)
                    metrics["Capture_urban_excl_freeway_10pct"] = {
                        "rate": round(cm_u["capture"], 6),
                        "captured": round(cm_u["captured_cases"], 2),
                        "y114_total": round(float(urban["y_114"].fillna(0).sum()), 2),
                        "n": int(len(urban)),
                        "n_units_10pct": cm_u["n_units"],
                        "score": "r_hsm",
                        "note": "排除快速／聯外後的 Capture@10%（r_hsm；本專案 SPF 適用範圍）",
                    }
                    # 市區適用範圍：HSM 年化 EB vs 答案年 114
                    ueb = eb_hsm.loc[urban.index].astype(float)
                    uy = urban["y_114"].fillna(0).astype(float)
                    if len(ueb):
                        u_mae = float(np.mean(np.abs(ueb - uy)))
                        u_rmse = float(np.sqrt(np.mean((ueb - uy) ** 2)))
                        try:
                            from scipy.stats import spearmanr as _sp

                            u_rho, u_p = _sp(ueb, uy)
                            u_rho, u_p = float(u_rho), float(u_p)
                        except Exception:
                            u_rho = float(np.corrcoef(ueb.rank(), uy.rank())[0, 1])
                            u_p = None
                        metrics["urban_prediction_vs_y114"] = {
                            "n": int(len(urban)),
                            "MAE": round(u_mae, 6),
                            "RMSE": round(u_rmse, 6),
                            "spearman_rho": round(u_rho, 6),
                            "spearman_pvalue": u_p,
                            "note": (
                                "排除快速／聯外後 HSM 年化 EB vs 114；"
                                "HSM Ch12 市區幹道 SPF 適用範圍（freeway 見 Ch18，已自推薦池剔除）"
                            ),
                        }
                        u_achr = {}
                        for pct in (0.10, 0.20, 0.30):
                            n_u = max(1, int(np.ceil(pct * len(urban))))
                            top_u = ueb.nlargest(n_u).index
                            hits = int((uy.loc[top_u] > 0).sum())
                            u_achr[f"AccHR_{int(pct * 100)}pct"] = {
                                "rate": round(hits / n_u, 6),
                                "hits": hits,
                                "n_units": n_u,
                            }
                        metrics["urban_AccHR_by_eb"] = u_achr
                        metrics["urban_AccHR_note"] = (
                            "排除快速／聯外後 AccHR@k（依年化 EB）；與市區 Capture 互補。"
                        )
        # 依訓練期件數分帶：樣本可靠度（AccHR／Capture／MAE）
        rel_rows = []
        for lo, hi, lab in ((0, 0, "y0"), (1, 2, "y1-2"), (3, 5, "y3-5"), (6, 9999, "y6+")):
            mask = (y_train >= lo) & (y_train <= hi)
            if int(mask.sum()) < 30:
                continue
            eh = eb_hsm.loc[mask]
            yh = y114.loc[mask]
            rh = r_hsm.loc[mask]
            n_b = max(1, int(np.ceil(0.10 * int(mask.sum()))))
            top_b = eh.nlargest(n_b).index
            tot_b = float(yh.sum()) or 1.0
            rel_rows.append(
                {
                    "band": lab,
                    "n": int(mask.sum()),
                    "MAE": round(float(np.mean(np.abs(eh - yh))), 4),
                    "AccHR_10pct": round(float((yh.loc[top_b] > 0).mean()), 4),
                    "Capture_10pct": round(float(yh.loc[rh.nlargest(n_b).index].sum() / tot_b), 4),
                    "y114_share": round(float(yh.sum() / max(float(y114.sum()), 1.0)), 4),
                }
            )
        metrics["sample_size_reliability"] = rel_rows
        metrics["sample_size_note"] = (
            "依訓練期 y_train 分帶：樣本越多 AccHR 越高；y0 帶靠 SPF，答案年易突變、Capture 弱。"
        )
        # 3×3 地理分塊各自篩選：檢視空間異質（非嚴格外推 holdout）
        if "lat" in df.columns and "lon" in df.columns:
            lat = df["lat"].astype(float)
            lon = df["lon"].astype(float)
            ok = lat.notna() & lon.notna()
            if int(ok.sum()) >= 200:
                latq = pd.qcut(lat[ok].rank(method="first"), 3, labels=False)
                lonq = pd.qcut(lon[ok].rank(method="first"), 3, labels=False)
                block = pd.Series(np.nan, index=df.index)
                block.loc[ok] = latq.to_numpy() * 3 + lonq.to_numpy()
                spat = []
                for b in sorted(block.dropna().unique()):
                    mask = block == b
                    if int(mask.sum()) < 80:
                        continue
                    cm_b = _capture_at(r_hsm.loc[mask], y114.loc[mask], 0.10)
                    n_b = max(1, int(np.ceil(0.10 * int(mask.sum()))))
                    top_b = eb_hsm.loc[mask].nlargest(n_b).index
                    spat.append(
                        {
                            "block": int(b),
                            "n": int(mask.sum()),
                            "Capture_10pct": round(cm_b["capture"], 4),
                            "AccHR_10pct": round(float((y114.loc[top_b] > 0).mean()), 4),
                            "y114": round(float(y114.loc[mask].sum()), 1),
                        }
                    )
                if spat:
                    caps = [x["Capture_10pct"] for x in spat]
                    metrics["spatial_block_screening"] = spat
                    metrics["spatial_block_summary"] = {
                        "n_blocks": len(spat),
                        "Capture_10pct_mean": round(float(np.mean(caps)), 4),
                        "Capture_10pct_std": round(float(np.std(caps)), 4),
                    }
                    metrics["spatial_block_note"] = (
                        "3×3 地理分塊各自算 Capture@10%／AccHR；檢視空間異質，非嚴格外推 holdout。"
                    )
        # 年化 EB 對 y114 線性校正（理想斜率≈1）
        try:
            x = eb_hsm.astype(float).to_numpy()
            y = y114.astype(float).to_numpy()
            X = np.column_stack([np.ones(len(x)), x])
            coef, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
            a_c, b_c = float(coef[0]), float(coef[1])
            yhat = a_c + b_c * x
            hi = eb_hsm >= float(eb_hsm.quantile(0.8))
            lo = eb_hsm <= float(eb_hsm.quantile(0.2))
            metrics["eb_calibration_linear"] = {
                "intercept": round(a_c, 4),
                "slope": round(b_c, 4),
                "MAE_calibrated": round(float(np.mean(np.abs(y - yhat))), 4),
                "obs_over_pred_top20pct": round(
                    float(y114[hi].mean() / max(float(eb_hsm[hi].mean()), 1e-9)), 4
                ),
                "obs_over_pred_bottom20pct": round(
                    float(y114[lo].mean() / max(float(eb_hsm[lo].mean()), 1e-9)), 4
                ),
                "note": (
                    "診斷用：用答案年 114 擬合的線性校正（有洩漏，不可當上線參數）。"
                    "上線／誠實報告見 eb_transfer_calibration（112→113 擬合）。"
                ),
            }
        except Exception:
            pass
        # 路口／路段分層 Capture／AccHR＋前10% 排序穩定性
        try:
            if "unit_type" in df.columns:
                ut = df["unit_type"].astype(str)
                by_ut = {}
                for label, mask in (
                    ("intersection", ut.str.contains("inter", case=False, na=False)),
                    ("segment", ~ut.str.contains("inter", case=False, na=False)),
                ):
                    if int(mask.sum()) < 50:
                        continue
                    cm_u = _capture_at(r_hsm.loc[mask], y114.loc[mask], 0.10)
                    n_u = max(1, int(np.ceil(0.10 * int(mask.sum()))))
                    top_u = eb_hsm.loc[mask].nlargest(n_u).index
                    by_ut[label] = {
                        "n": int(mask.sum()),
                        "Capture_10pct": round(cm_u["capture"], 4),
                        "AccHR_10pct": round(float((y114.loc[top_u] > 0).mean()), 4),
                        "y114": round(float(y114.loc[mask].sum()), 1),
                    }
                metrics["Capture_AccHR_by_unit_type"] = by_ut
            psi_h = eb_hsm - (
                df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else eb_hsm * 0
            )
            n10g = max(1, int(np.ceil(0.10 * len(df))))
            top_r = set(r_hsm.nlargest(n10g).index)
            top_eb = set(eb_hsm.nlargest(n10g).index)
            top_psi = set(psi_h.nlargest(n10g).index)
            top_hist = set((y_train / L).nlargest(n10g).index)

            def _jacc(a, b):
                return len(a & b) / max(len(a | b), 1)

            metrics["ranking_stability_top10"] = {
                "n_top": n10g,
                "jaccard_r_eb": round(_jacc(top_r, top_eb), 4),
                "jaccard_r_psi": round(_jacc(top_r, top_psi), 4),
                "jaccard_r_history": round(_jacc(top_r, top_hist), 4),
                "jaccard_eb_psi": round(_jacc(top_eb, top_psi), 4),
                "note": (
                    "前10% 排序重疊（Jaccard）；與純歷史重疊高表示觀測主導篩選。"
                ),
            }
            # EB 權重 w 與訓練期 0 件帶：量化模型增量（非純歷史）
            w_s = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * (df["mu_nb"].fillna(0).astype(float) * years))
            if "mu_nb" not in df.columns:
                w_s = pd.Series(0.5, index=df.index)
            mask0 = y_train <= 0
            z_hist = {"n": int(mask0.sum())}
            if int(mask0.sum()) >= 80:
                mu_rate = (
                    df["mu_nb"].fillna(0).astype(float) / L
                    if "mu_nb" in df.columns
                    else r_hsm * 0
                )
                cm_mu = _capture_at(mu_rate.loc[mask0], y114.loc[mask0], 0.10)
                cm_rh = _capture_at(r_hsm.loc[mask0], y114.loc[mask0], 0.10)
                n0 = max(1, int(np.ceil(0.10 * int(mask0.sum()))))
                top0 = mu_rate.loc[mask0].nlargest(n0).index
                z_hist.update(
                    {
                        "y114_share": round(float(y114[mask0].sum() / max(float(y114.sum()), 1.0)), 4),
                        "Capture_mu_L_10pct": round(cm_mu["capture"], 4),
                        "Capture_r_hsm_10pct": round(cm_rh["capture"], 4),
                        "AccHR_mu_L_10pct": round(float((y114.loc[top0] > 0).mean()), 4),
                        "note": "訓練期 0 件：應靠 SPF μ；Capture 低表示答案年突變／外推難。",
                    }
                )
            metrics["eb_weight_and_zero_history"] = {
                "w_hsm": {
                    "mean": round(float(w_s.mean()), 4),
                    "p10": round(float(w_s.quantile(0.1)), 4),
                    "p50": round(float(w_s.quantile(0.5)), 4),
                    "p90": round(float(w_s.quantile(0.9)), 4),
                },
                "zero_history": z_hist,
                "note": "HSM w=1/(1+k·μ·Y)；w 低→信觀測。零歷史帶能量化模型相對純歷史的增量。",
            }
            # 跨年穩定：112→113 伪留出；113熱點／年化EB → 114
            if "y_112" in df.columns and "y_113" in df.columns:
                y112 = df["y_112"].fillna(0).astype(float)
                y113 = df["y_113"].fillna(0).astype(float)
                mu_a = df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else eb_hsm * 0
                w1 = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * mu_a)
                eb_112 = w1 * mu_a + (1.0 - w1) * y112
                r_112 = eb_112 / L
                cm_113 = _capture_at(r_112, y113, 0.10)
                cm_hot = _capture_at(y113 / L, y114, 0.10)
                n10t = max(1, int(np.ceil(0.10 * len(df))))
                achr_113 = float((y113.loc[eb_112.nlargest(n10t).index] > 0).mean())

                def _spr(a, b):
                    return float(pd.Series(a).rank().corr(pd.Series(b).rank()))

                metrics["year_transfer_stability"] = {
                    "Capture_eb112_on_y113_10pct": round(cm_113["capture"], 4),
                    "AccHR_eb112_on_y113_10pct": round(achr_113, 4),
                    "Capture_hot113_on_y114_10pct": round(cm_hot["capture"], 4),
                    "Capture_eb_hsm_on_y114_10pct": round(
                        _capture_at(r_hsm, y114, 0.10)["capture"], 4
                    ),
                    "spearman_y112_y113": round(_spr(y112, y113), 4),
                    "spearman_y113_y114": round(_spr(y113, y114), 4),
                    "spearman_eb_y114": round(_spr(eb_hsm, y114), 4),
                    "note": (
                        "112→113 伪留出與 113→114 熱點轉移；檢視跨年排序穩定。"
                    ),
                }
            # 推薦池 CMF／預期降幅稽核（用年化 HSM EB，不用混期儲存 μ_after）
            if "recommend" in df.columns:
                rec = df[df["recommend"].fillna(False) == True].copy()
                if len(rec) and "cmf" in rec.columns:
                    cmf_s = rec["cmf"].astype(float)
                    p_s = rec["p"].astype(float) if "p" in rec.columns else pd.Series(1.0, index=rec.index)
                    eb_s = eb_hsm.loc[rec.index].astype(float)
                    delta_s = eb_s * p_s * (1.0 - cmf_s.fillna(1.0))
                    red = (delta_s / eb_s.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)
                    tcol = (
                        "treatment_short"
                        if "treatment_short" in rec.columns
                        else ("treatment" if "treatment" in rec.columns else None)
                    )
                    top_t = (
                        rec[tcol].astype(str).value_counts().head(8).to_dict() if tcol else {}
                    )
                    lit_map = {
                        "機車待轉區／左轉動線": {
                            "cmf_used": 0.75,
                            "lit_range": "0.72–0.86（Clearinghouse 左轉保護時相近似）",
                            "stance": "保守示意；非機車專屬實證",
                        },
                        "新設號誌（紅綠燈）／停讓": {
                            "cmf_used": 0.78,
                            "lit_range": "約 0.7–0.9（新設號誌／停標視情境）",
                            "stance": "偏保守並乘 p",
                        },
                        "行人停讓線／行人時相": {
                            "cmf_used": None,
                            "lit_range": "約 0.7–0.8 示意；p 常低",
                            "stance": "有效降幅看 p·(1−CMF)",
                        },
                        "速限檢討＋減速標線／設施": {
                            "cmf_used": None,
                            "lit_range": "速限／減速設施文獻差異大",
                            "stance": "個案示意",
                        },
                    }
                    lit_rows = []
                    for name, n_t in (top_t or {}).items():
                        info = lit_map.get(str(name), {})
                        lit_rows.append(
                            {
                                "treatment": str(name),
                                "n": int(n_t) if not isinstance(n_t, dict) else int(n_t),
                                **{k: v for k, v in info.items() if v is not None or k == "cmf_used"},
                            }
                        )
                    metrics["cmf_recommend_audit"] = {
                        "n_recommend": int(len(rec)),
                        "cmf_missing": int(cmf_s.isna().sum()),
                        "cmf_mean": round(float(cmf_s.dropna().mean()), 4) if cmf_s.notna().any() else None,
                        "p_applicable_mean": round(float(p_s.mean()), 4),
                        "mean_delta": round(float(delta_s.mean()), 4),
                        "mean_reduction_rate": round(float(red.mean()), 4) if red.notna().any() else None,
                        "share_reduction_5_40pct": round(float(((red >= 0.05) & (red <= 0.40)).mean()), 4)
                        if red.notna().any()
                        else None,
                        "top_treatments": top_t,
                        "literature_by_treatment": lit_rows,
                        "note": (
                            "推薦池 CMF 與預期降幅（年化 EB·p·(1−CMF)）；"
                            "常見約 5–40%。文獻區間為對照，非臺南校正。"
                        ),
                    }
            # 熱點偽陽性／迴歸均值誠實揭露（AccHR 互補：前 k% 中答案年 0 件）
            n10_fp = max(1, int(np.ceil(0.10 * len(df))))
            top_eb_fp = eb_hsm.nlargest(n10_fp).index
            fp_mask = y114.loc[top_eb_fp] <= 0
            top_hist_fp = (y_train / L).nlargest(n10_fp).index
            fp_hist = y114.loc[top_hist_fp] <= 0
            both_yr = (
                (df["y_112"].fillna(0).astype(float) > 0) & (df["y_113"].fillna(0).astype(float) > 0)
                if "y_112" in df.columns and "y_113" in df.columns
                else pd.Series(False, index=df.index)
            )
            both_in_top = [i for i in top_eb_fp if bool(both_yr.loc[i])]
            single_in_top = [i for i in top_eb_fp if not bool(both_yr.loc[i])]
            rec_fp: dict = {}
            if "recommend" in df.columns:
                rec_ix = df.index[df["recommend"].fillna(False) == True]
                if len(rec_ix):
                    resid_rec = y114.loc[rec_ix] - eb_hsm.loc[rec_ix]
                    rec_fp = {
                        "n": int(len(rec_ix)),
                        "zero_y114_share": round(float((y114.loc[rec_ix] <= 0).mean()), 4),
                        "overpred_share": round(float((resid_rec < 0).mean()), 4),
                        "mean_resid": round(float(resid_rec.mean()), 4),
                        "note": (
                            "推薦池對答案年：zero_y114＝投資後可能無事故（偽陽性風險）；"
                            "overpred_share／mean_resid＜0 表示年化 EB 仍略高估。"
                        ),
                    }
            metrics["hotspot_fp_honesty"] = {
                "top10_by_eb": {
                    "n": n10_fp,
                    "FP_rate_y114_zero": round(float(fp_mask.mean()), 4),
                    "AccHR": round(float(1.0 - fp_mask.mean()), 4),
                    "FP_mean_y_train": round(float(y_train.loc[top_eb_fp][fp_mask].mean()), 4)
                    if int(fp_mask.sum())
                    else None,
                    "TP_mean_y_train": round(float(y_train.loc[top_eb_fp][~fp_mask].mean()), 4)
                    if int((~fp_mask).sum())
                    else None,
                    "both_train_years_share": round(len(both_in_top) / max(n10_fp, 1), 4),
                    "FP_both_years": round(float((y114.loc[both_in_top] <= 0).mean()), 4)
                    if both_in_top
                    else None,
                    "FP_single_year": round(float((y114.loc[single_in_top] <= 0).mean()), 4)
                    if single_in_top
                    else None,
                },
                "top10_by_history": {
                    "n": n10_fp,
                    "FP_rate_y114_zero": round(float(fp_hist.mean()), 4),
                },
                "recommend_pool": rec_fp,
                "note": (
                    "FP＝前10% 熱點在答案年 114 仍 0 件（迴歸均值／運氣）；"
                    "與 AccHR、Capture 互補。非分類準確率。"
                ),
            }
            # 過散 k／φ 誠實稽核＋路型殘差（HSM：Var=μ+kμ²；本專案 k=1/φ）
            mu_a = df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else eb_hsm * 0
            n_pred_k = mu_a * years
            k_store = 1.0 / max(phi, 1e-9)
            mask_k = n_pred_k > 0.1
            k_ct = None
            if int(mask_k.sum()) >= 80:
                yw = y_train.loc[mask_k]
                mw = n_pred_k.loc[mask_k]
                k_ct = float((((yw - mw) ** 2 - mw) / (mw ** 2)).mean())
            m_np = float(n_pred_k.mean())
            v_y = float(y_train.var())
            k_mom = float((v_y - m_np) / (m_np * m_np)) if m_np > 1e-9 and v_y > m_np else None

            def _pearson_ratio(k0: float) -> float:
                var = n_pred_k + float(k0) * (n_pred_k ** 2)
                var = var.clip(lower=1e-9)
                chi = float(((y_train - n_pred_k) ** 2 / var).sum())
                return chi / max(len(df) - 1, 1)

            k_grid = [0.5, 1.0, 2.0, 4.0, 8.0]
            k_sens = []
            for k0 in k_grid:
                w_k = 1.0 / (1.0 + float(k0) * n_pred_k)
                eb_k = (w_k * n_pred_k + (1.0 - w_k) * y_train) / years
                r_k = eb_k / L
                cm_k = _capture_at(r_k, y114, 0.10)
                k_sens.append(
                    {
                        "k": k0,
                        "pearson_ratio": round(_pearson_ratio(k0), 4),
                        "Capture_10pct": round(cm_k["capture"], 4),
                        "MAE_vs_y114": round(float(np.mean(np.abs(y114 - eb_k))), 4),
                    }
                )
            # 找 Pearson≈1 的 k（線性插值相鄰格點）
            k_pearson1 = None
            for a, b in zip(k_sens[:-1], k_sens[1:]):
                pa, pb = a["pearson_ratio"], b["pearson_ratio"]
                if (pa - 1.0) * (pb - 1.0) <= 0 and pa != pb:
                    k_pearson1 = round(
                        a["k"] + (1.0 - pa) * (b["k"] - a["k"]) / (pb - pa), 4
                    )
                    break
            rc_rows = []
            if "road_class" in df.columns:
                tmp_rc = pd.DataFrame(
                    {
                        "rc": df["road_class"].astype(str),
                        "eb": eb_hsm.astype(float),
                        "y114": y114.astype(float),
                        "L": L.astype(float),
                        "resid": (y114 - eb_hsm).astype(float),
                    },
                    index=df.index,
                )
                for rc, g in tmp_rc.groupby("rc"):
                    if len(g) < 30:
                        continue
                    r_rc = g["eb"] / g["L"]
                    cm_rc = _capture_at(r_rc, g["y114"], 0.10)
                    rc_rows.append(
                        {
                            "road_class": rc,
                            "n": int(len(g)),
                            "MAE": round(float(g["resid"].abs().mean()), 4),
                            "mean_resid": round(float(g["resid"].mean()), 4),
                            "eb_mean": round(float(g["eb"].mean()), 4),
                            "y114_mean": round(float(g["y114"].mean()), 4),
                            "Capture_10pct": round(cm_rc["capture"], 4),
                        }
                    )
            metrics["overdispersion_k_audit"] = {
                "phi_stored": round(float(phi), 4),
                "k_stored": round(float(k_store), 4),
                "k_mom_global": round(k_mom, 4) if k_mom is not None else None,
                "k_cameron_trivedi": round(k_ct, 4) if k_ct is not None else None,
                "k_pearson_approx_1": k_pearson1,
                "pearson_at_stored_k": round(_pearson_ratio(k_store), 4),
                "k_sensitivity": k_sens,
                "road_class_residuals": rc_rows,
                "note": (
                    "HSM k 過散參數：Pearson≈1 較貼訓練變異；"
                    "Capture@10% 對 k 不敏感＝排序多由觀測主導。"
                    "路型 MAE／殘差揭露 SPF 適用異質（快速／聯外最弱）。"
                    "本 tick 不改預設 k，僅誠實量化。"
                ),
            }
            # 路口 length_m 代理敏感度（預設 50m；非實測影響 r=EB/L 混池排序）
            if "unit_type" in df.columns and not v2:
                ut_s = df["unit_type"].astype(str)
                L_base = L.astype(float).copy()
                n10_lp = max(1, int(np.ceil(0.10 * len(df))))
                top50 = set((eb_hsm / L_base).nlargest(n10_lp).index)
                ix_mask = ut_s == "intersection"
                n_ix10 = max(1, int(np.ceil(0.10 * int(ix_mask.sum())))) if int(ix_mask.sum()) else 1
                lp_rows = []
                for Lm in (30.0, 50.0, 80.0, 100.0):
                    L_alt = L_base.copy()
                    L_alt.loc[ix_mask] = float(Lm)
                    r_alt = eb_hsm / L_alt
                    top_alt = set(r_alt.nlargest(n10_lp).index)
                    cm_all = _capture_at(r_alt, y114, 0.10)
                    cm_ix = (
                        _capture_at(eb_hsm.loc[ix_mask] / L_alt.loc[ix_mask], y114.loc[ix_mask], 0.10)
                        if int(ix_mask.sum()) >= 40
                        else {"capture": None}
                    )
                    jacc = len(top_alt & top50) / max(len(top_alt | top50), 1)
                    ix_share = float((ut_s.loc[list(top_alt)] == "intersection").mean()) if top_alt else 0.0
                    lp_rows.append(
                        {
                            "intersection_length_m": Lm,
                            "Capture_10pct": round(cm_all["capture"], 4),
                            "Capture_intersection_10pct": round(cm_ix["capture"], 4)
                            if cm_ix["capture"] is not None
                            else None,
                            "jaccard_vs_50m": round(jacc, 4),
                            "intersection_share_top10": round(ix_share, 4),
                        }
                    )
                metrics["length_proxy_sensitivity"] = {
                    "default_intersection_length_m": 50.0,
                    "n_intersection": int(ix_mask.sum()),
                    "grid": lp_rows,
                    "note": (
                        "路口 length 為代理：縮短會抬高 r、混池前10% 路口占比上升；"
                        "路口內 Capture 不變（同分母縮放）。跨路口／路段混比需保守。"
                    ),
                }
            # 預算反事實：同額熱點配置 vs 模型推薦；嚴重度篩選誠實
            bud_rows = []
            for tier in (1000, 3000, 5000, 6800, 10000):
                try:
                    bb = build_budget(int(tier))
                except Exception:
                    continue
                d_m = float(bb.get("delta_model") or 0)
                d_h = float(bb.get("delta_hotspot_same_budget") or 0)
                bud_rows.append(
                    {
                        "budget_wan": int(tier),
                        "n_selected": int(bb.get("n") or 0),
                        "spent": float(bb.get("spent") or 0),
                        "delta_model": round(d_m, 2),
                        "delta_severity_model": round(float(bb.get("delta_severity_model") or 0), 2),
                        "delta_hotspot_same_budget": round(d_h, 2),
                        "lift_vs_hotspot": round(d_m / d_h, 4) if d_h > 1e-9 else None,
                    }
                )
            if bud_rows:
                metrics["budget_counterfactual_audit"] = {
                    "tiers": bud_rows,
                    "note": (
                        "同預算下模型預期降幅 delta_model 對純熱點配置；"
                        "lift>1 表示模型優於同額熱點。嚴重度為受傷+10×死亡代理，非完整 EPDO。"
                    ),
                }
            if "severity_114" in df.columns:
                sev = df["severity_114"].fillna(0).astype(float)
                n10_s = max(1, int(np.ceil(0.10 * len(df))))
                top_eb_s = r_hsm.nlargest(n10_s).index
                sev_cap = float(sev.loc[top_eb_s].sum() / max(float(sev.sum()), 1.0))
                cnt_cap = float(y114.loc[top_eb_s].sum() / max(float(y114.sum()), 1.0))
                hi = sev >= 5
                hi_n = int(hi.sum())
                hi_hit = int(hi.loc[top_eb_s].sum()) if hi_n else 0
                sev_train_cap = None
                jacc_sev = None
                if "severity_train" in df.columns:
                    r_sev = df["severity_train"].fillna(0).astype(float) / L
                    top_sev = r_sev.nlargest(n10_s).index
                    sev_train_cap = {
                        "Capture_count_10pct": round(
                            float(y114.loc[top_sev].sum() / max(float(y114.sum()), 1.0)), 4
                        ),
                        "Capture_severity_10pct": round(
                            float(sev.loc[top_sev].sum() / max(float(sev.sum()), 1.0)), 4
                        ),
                    }
                    jacc_sev = round(
                        len(set(top_eb_s) & set(top_sev)) / max(len(set(top_eb_s) | set(top_sev)), 1),
                        4,
                    )
                metrics["severity_screening_honesty"] = {
                    "EB_screen_Capture_count_10pct": round(cnt_cap, 4),
                    "EB_screen_Capture_severity_10pct": round(sev_cap, 4),
                    "high_severity_ge5": {
                        "n": hi_n,
                        "recall_in_EB_top10": round(hi_hit / max(hi_n, 1), 4),
                        "hits": hi_hit,
                    },
                    "mean_severity_per_crash_top10": round(
                        float(sev.loc[top_eb_s].sum() / max(float(y114.loc[top_eb_s].sum()), 1.0)), 4
                    ),
                    "mean_severity_per_crash_all": round(
                        float(sev.sum() / max(float(y114.sum()), 1.0)), 4
                    ),
                    "severity_train_screen": sev_train_cap,
                    "jaccard_EB_vs_severity_train_top10": jacc_sev,
                    "note": (
                        "嚴重度≈受傷+10×死亡；EB 件數排序與嚴重度排序重疊高時，"
                        "件數熱點大致也能抓重傷熱點，但仍非社會成本最佳化。"
                    ),
                }
            # EB 分解／缺值／答案年洩漏誠實：SPF 權重低＝排序近純歷史
            mu_d = df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else eb_hsm * 0
            n_pred_d = mu_d * years
            w_d = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * n_pred_d)
            eb_d = (w_d * n_pred_d + (1.0 - w_d) * y_train) / years
            spf_part = (w_d * n_pred_d) / years
            spf_share = (spf_part / eb_d.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)
            miss = {
                c: round(float(df[c].isna().mean()), 4)
                for c in df.columns
                if float(df[c].isna().mean()) >= 0.01
            }
            label_cols = [c for c in df.columns if str(c) in ("y_114", "severity_114", "y_115") or str(c).endswith("_114_f")]
            corr_rows = []
            for c in (
                "y_train",
                "eb",
                "r",
                "mu_nb",
                "severity_train",
                "pct_motorcycle",
                "speed_median",
            ):
                if c not in df.columns:
                    continue
                try:
                    corr_rows.append(
                        {
                            "feature": c,
                            "corr_y114": _finite(pd.Series(df[c]).corr(y114)),
                            "corr_y_train": _finite(pd.Series(df[c]).corr(y_train)),
                        }
                    )
                except Exception:
                    pass
            z0 = y_train <= 0
            rec_m = (
                df["recommend"].fillna(False) == True
                if "recommend" in df.columns
                else pd.Series(False, index=df.index)
            )
            metrics["prediction_decomposition_honesty"] = {
                "w_hsm_mean": round(float(w_d.mean()), 4),
                "spf_share_of_eb": {
                    "mean": round(float(spf_share.mean()), 4),
                    "p50": round(float(spf_share.median()), 4),
                    "y0_mean": round(float(spf_share.loc[z0].mean()), 4) if int(z0.sum()) else None,
                    "y_pos_mean": round(float(spf_share.loc[~z0].mean()), 4)
                    if int((~z0).sum())
                    else None,
                    "recommend_mean": round(float(spf_share.loc[rec_m].mean()), 4)
                    if int(rec_m.sum())
                    else None,
                },
                "mu_nb_corr_y114": _finite(mu_d.corr(y114)),
                "y_train_corr_y114": _finite(y_train.corr(y114)),
                "feature_correlations": corr_rows,
                "missingness_ge_1pct": miss,
                "label_year_columns_present": label_cols,
                "label_year_dupes_dropped": list(df.attrs.get("label_year_dupes_dropped") or []),
                "note": (
                    "EB= w·μ+(1−w)·歷史；推薦池 SPF 占比低＝改善排序近訓練期事故。"
                    "μ 與 114 相關弱、y_train 強屬預期，非把 114 當特徵。"
                    "y_114／severity_114 僅答案年驗證；合併產生的 _f 複本已丟棄。"
                ),
            }
            # 空間殘差鄰近相關＋工法適用占比 p 稽核；揭露無 AADT 曝露
            spatial_res = None
            if "lat" in df.columns and "lon" in df.columns:
                resid_s = (y114 - eb_hsm).astype(float)
                try:
                    rbin = pd.qcut(df["lat"].rank(method="first"), 12, labels=False)
                    cbin = pd.qcut(df["lon"].rank(method="first"), 12, labels=False)
                    tmp_s = pd.DataFrame(
                        {"resid": resid_s, "rbin": rbin, "cbin": cbin}, index=df.index
                    )
                    cell_mean = tmp_s.groupby(["rbin", "cbin"])["resid"].transform("mean")
                    n_cell = tmp_s.groupby(["rbin", "cbin"])["resid"].transform("count")
                    neigh = (n_cell * cell_mean - resid_s) / (n_cell - 1).replace(0, np.nan)
                    spatial_res = {
                        "neighbor_resid_corr": round(float(resid_s.corr(neigh)), 4),
                        "grid": "12x12_quantile",
                        "note": (
                            "殘差與同格鄰近均值相關；低＝EB 後空間聚集弱。"
                            "非嚴格 Moran’s I。"
                        ),
                    }
                except Exception:
                    spatial_res = None
            if spatial_res:
                metrics["spatial_residual_honesty"] = spatial_res
            exposure_gap = {
                "has_aadt": any(c.lower() == "aadt" for c in df.columns),
                "has_vkt": any(c.lower() == "vkt" for c in df.columns),
                "length_m_complete": bool(
                    "length_m" in df.columns and float(df["length_m"].isna().mean()) < 0.01
                ),
                "note": (
                    "無 AADT／VKT 曝露時，r=EB/L 僅以長度正規化；"
                    "跨流量差異大的單元比較需保守。"
                ),
            }
            metrics["exposure_data_gap"] = exposure_gap
            if "recommend" in df.columns and "p" in df.columns:
                rec_p = df[df["recommend"].fillna(False) == True].copy()
                if len(rec_p):
                    p_s = rec_p["p"].astype(float)
                    cmf_s = (
                        rec_p["cmf"].astype(float)
                        if "cmf" in rec_p.columns
                        else pd.Series(1.0, index=rec_p.index)
                    )
                    eff = p_s * (1.0 - cmf_s.fillna(1.0))
                    tcol = (
                        "treatment_short"
                        if "treatment_short" in rec_p.columns
                        else ("treatment" if "treatment" in rec_p.columns else None)
                    )
                    by_t = []
                    if tcol:
                        for t, g in rec_p.groupby(rec_p[tcol].astype(str)):
                            by_t.append(
                                {
                                    "treatment": t,
                                    "n": int(len(g)),
                                    "p_mean": round(float(g["p"].astype(float).mean()), 4),
                                    "p_min": round(float(g["p"].astype(float).min()), 4),
                                    "cmf_mean": round(float(g["cmf"].astype(float).mean()), 4)
                                    if "cmf" in g.columns
                                    else None,
                                    "eff_reduction_mean": round(
                                        float(
                                            (
                                                g["p"].astype(float)
                                                * (1.0 - g["cmf"].astype(float).fillna(1.0))
                                            ).mean()
                                        ),
                                        4,
                                    )
                                    if "cmf" in g.columns
                                    else None,
                                }
                            )
                        by_t = sorted(by_t, key=lambda x: -x["n"])
                    metrics["treatment_p_audit"] = {
                        "n_recommend": int(len(rec_p)),
                        "p_mean": round(float(p_s.mean()), 4),
                        "p_p50": round(float(p_s.median()), 4),
                        "share_p_lt_0_5": round(float((p_s < 0.5).mean()), 4),
                        "share_p_ge_0_8": round(float((p_s >= 0.8).mean()), 4),
                        "eff_reduction_mean": round(float(eff.mean()), 4),
                        "by_treatment": by_t[:8],
                        "exposure_data_gap": exposure_gap,
                        "note": (
                            "μ_after=EB·(1−p+p·CMF)；p＝型態適用占比。"
                            "p 低（如行人工法）會大幅折減預期降幅。"
                        ),
                    }
            # 舊混期 EB vs HSM 年化：排序幾乎同、量值不同；答案年熱點漏網
            eb_leg = (
                df["eb"].fillna(0).astype(float) if "eb" in df.columns else eb_hsm * years
            )
            r_leg = eb_leg / L
            n10_m = max(1, int(np.ceil(0.10 * len(df))))
            n20_m = max(1, int(np.ceil(0.20 * len(df))))
            top_h = set(r_hsm.nlargest(n10_m).index)
            top_l = set(r_leg.nlargest(n10_m).index)
            jacc_hl = len(top_h & top_l) / max(len(top_h | top_l), 1)
            ratio = (eb_leg / eb_hsm.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)
            metrics["legacy_vs_hsm_honesty"] = {
                "jaccard_top10_r": round(jacc_hl, 4),
                "spearman_eb": round(
                    float(pd.Series(eb_hsm).rank().corr(pd.Series(eb_leg).rank())), 4
                ),
                "Capture_hsm_10pct": round(_capture_at(r_hsm, y114, 0.10)["capture"], 4),
                "Capture_legacy_10pct": round(_capture_at(r_leg, y114, 0.10)["capture"], 4),
                "legacy_over_hsm_mean_ratio": round(float(ratio.mean()), 4),
                "MAE_hsm": round(float(np.mean(np.abs(y114 - eb_hsm))), 4),
                "MAE_legacy": round(float(np.mean(np.abs(y114 - eb_leg))), 4),
                "note": (
                    "地圖／儲存 eb 為混期（約高估 ×Y）；排序與年化幾乎重合，"
                    "計數誤差必須用年化 EB。勿把 legacy 量值當一年期望。"
                ),
            }
            top_y114 = set(y114.nlargest(n10_m).index)
            top20_h = set(r_hsm.nlargest(n20_m).index)
            missed_ix = list(top_y114 - top20_h)
            miss_y = float(y114.loc[missed_ix].sum()) if missed_ix else 0.0
            zero_in_hot = float((y_train.loc[list(top_y114)] <= 0).mean()) if top_y114 else None
            rc_miss = {}
            ut_miss = {}
            if missed_ix:
                if "road_class" in df.columns:
                    rc_miss = (
                        df.loc[missed_ix, "road_class"].astype(str).value_counts().head(6).to_dict()
                    )
                if "unit_type" in df.columns:
                    ut_miss = (
                        df.loc[missed_ix, "unit_type"].astype(str).value_counts().to_dict()
                    )
            si_n = (
                int(df["sample_insufficient"].fillna(False).astype(bool).sum())
                if "sample_insufficient" in df.columns
                else None
            )
            si_rec = None
            if si_n is not None and "recommend" in df.columns:
                si_rec = int(
                    (
                        df["sample_insufficient"].fillna(False).astype(bool)
                        & df["recommend"].fillna(False).astype(bool)
                    ).sum()
                )
            metrics["missed_hotspot_honesty"] = {
                "y114_top10_n": n10_m,
                "overlap_EB_top10": round(len(top_y114 & top_h) / max(n10_m, 1), 4),
                "missed_by_EB_top20_n": len(missed_ix),
                "missed_share_of_y114_top10": round(len(missed_ix) / max(n10_m, 1), 4),
                "missed_y114_cases": round(miss_y, 1),
                "missed_y114_share_of_all": round(miss_y / max(float(y114.sum()), 1.0), 4),
                "y114_top10_zero_train_share": round(zero_in_hot, 4) if zero_in_hot is not None else None,
                "missed_road_class": rc_miss,
                "missed_unit_type": ut_miss,
                "sample_insufficient_n": si_n,
                "sample_insufficient_recommend_n": si_rec,
                "note": (
                    "答案年熱點未進 EB 前20%＝突變／曝露不足／freeway 限制；"
                    "sample_insufficient 不進推薦。Capture 無法＝100%。"
                ),
            }
            # 夜間／雨／機車條件分層（pct>0 或門檻；多數單元 pct=0）
            def _stratum_row(mask: pd.Series, label: str) -> dict | None:
                n_s = int(mask.sum())
                if n_s < 80:
                    return None
                rr = r_hsm.loc[mask]
                yy = y114.loc[mask]
                ee = eb_hsm.loc[mask]
                cm = _capture_at(rr, yy, 0.10)
                n_top = max(1, int(np.ceil(0.10 * n_s)))
                top_s = rr.nlargest(n_top).index
                return {
                    "stratum": label,
                    "n": n_s,
                    "y114_share": round(float(yy.sum() / max(float(y114.sum()), 1.0)), 4),
                    "Capture_10pct": round(cm["capture"], 4),
                    "AccHR_10pct": round(float((yy.loc[top_s] > 0).mean()), 4),
                    "MAE": round(float(np.mean(np.abs(yy - ee))), 4),
                }

            strata = []
            if "pct_night" in df.columns:
                pn = df["pct_night"].fillna(0).astype(float)
                for lab, msk in (("night_gt0", pn > 0), ("night_eq0", pn <= 0)):
                    row = _stratum_row(msk, lab)
                    if row:
                        strata.append(row)
            if "pct_rain" in df.columns:
                pr = df["pct_rain"].fillna(0).astype(float)
                for lab, msk in (("rain_gt0", pr > 0), ("rain_eq0", pr <= 0)):
                    row = _stratum_row(msk, lab)
                    if row:
                        strata.append(row)
            if "pct_motorcycle" in df.columns:
                pm = df["pct_motorcycle"].fillna(0).astype(float)
                for lab, msk in (("moto_ge25", pm >= 0.25), ("moto_lt25", pm < 0.25)):
                    row = _stratum_row(msk, lab)
                    if row:
                        strata.append(row)
            if strata:
                metrics["condition_stratum_honesty"] = {
                    "strata": strata,
                    "note": (
                        "夜間／雨特徵多為 0；gt0 子集事故密度高但層內 Capture 較低。"
                        "機車≥25% 占大多數答案年事故，層內排序仍非完美。"
                    ),
                }
            # 誠實總表：給評審／自我核對的關鍵數字一覽
            fp = metrics.get("hotspot_fp_honesty") or {}
            od = metrics.get("overdispersion_k_audit") or {}
            bc = metrics.get("budget_counterfactual_audit") or {}
            mh = metrics.get("missed_hotspot_honesty") or {}
            lg = metrics.get("legacy_vs_hsm_honesty") or {}
            pdh = metrics.get("prediction_decomposition_honesty") or {}
            cmf_a = metrics.get("cmf_recommend_audit") or {}
            urb = metrics.get("urban_prediction_vs_y114") or {}
            lift6800 = None
            if isinstance(bc.get("tiers"), list):
                for t in bc["tiers"]:
                    if int(t.get("budget_wan") or 0) == 6800:
                        lift6800 = t.get("lift_vs_hotspot")
                        break
            # 轉移校正：用 112→113 擬合 a+b·EB，套到年化 EB 對 114（不洩漏答案年）
            if "y_112" in df.columns and "y_113" in df.columns and "mu_nb" in df.columns:
                y112_c = df["y_112"].fillna(0).astype(float)
                y113_c = df["y_113"].fillna(0).astype(float)
                mu_c = df["mu_nb"].fillna(0).astype(float)
                w1_c = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * mu_c)
                eb_112_c = w1_c * mu_c + (1.0 - w1_c) * y112_c
                x_c = eb_112_c.to_numpy(dtype=float)
                y_c = y113_c.to_numpy(dtype=float)
                if len(x_c) >= 80 and float(np.var(x_c)) > 1e-12:
                    Xc = np.column_stack([np.ones(len(x_c)), x_c])
                    coef_t, _, _, _ = np.linalg.lstsq(Xc, y_c, rcond=None)
                    a_t, b_t = float(coef_t[0]), float(coef_t[1])
                    eb_cal = np.clip(a_t + b_t * eb_hsm.to_numpy(dtype=float), 0.0, None)
                    eb_cal_s = pd.Series(eb_cal, index=df.index)
                    mae_cal = float(np.mean(np.abs(y114.to_numpy(dtype=float) - eb_cal)))
                    mae_raw = float(np.mean(np.abs(y114 - eb_hsm)))
                    n10_c = max(1, int(np.ceil(0.10 * len(df))))
                    j_rank = len(
                        set(r_hsm.nlargest(n10_c).index) & set((eb_cal_s / L).nlargest(n10_c).index)
                    ) / max(n10_c, 1)
                    metrics["eb_transfer_calibration"] = {
                        "fit": "EB(μ,y112) → y113；apply to EB_annual → y114",
                        "intercept": round(a_t, 4),
                        "slope": round(b_t, 4),
                        "MAE_raw_hsm": round(mae_raw, 4),
                        "MAE_transfer_cal": round(mae_cal, 4),
                        "MAE_improvement": round(mae_raw - mae_cal, 4),
                        "top10_jaccard_vs_raw": round(j_rank, 4),
                        "clip_to_zero_share": round(float((eb_cal_s <= 0).mean()), 4),
                        "clip_to_zero_n": int((eb_cal_s <= 0).sum()),
                        "note": (
                            "無 114 洩漏的計數校正；斜率≈1 時近似平移。"
                            "排序幾乎不變（不作推薦重排）；僅強化可解釋計數誤差。"
                            "EB_cal=max(a+b·EB,0)；負截距可能把低 EB 夾成 0。"
                        ),
                    }
                    if "unit_type" in df.columns:
                        ut = df["unit_type"].astype(str)
                        fac_rows = []
                        for fac_name, mask in (
                            ("segment", ut != "intersection"),
                            ("intersection", ut == "intersection"),
                        ):
                            if int(mask.sum()) < 50:
                                continue
                            mae_raw_fac = float(
                                np.mean(
                                    np.abs(
                                        y114.loc[mask].to_numpy(dtype=float)
                                        - eb_hsm.loc[mask].to_numpy(dtype=float)
                                    )
                                )
                            )
                            mae_cal_fac = float(
                                np.mean(
                                    np.abs(
                                        y114.loc[mask].to_numpy(dtype=float)
                                        - eb_cal_s.loc[mask].to_numpy(dtype=float)
                                    )
                                )
                            )
                            L_fac = L.loc[mask]
                            y_fac = y114.loc[mask]
                            eb_raw_fac = eb_hsm.loc[mask] / L_fac
                            eb_cal_fac_r = eb_cal_s.loc[mask] / L_fac
                            cap_raw_fac = _capture_at(eb_raw_fac, y_fac, 0.10)
                            cap_cal_fac = _capture_at(eb_cal_fac_r, y_fac, 0.10)
                            n10_fac = max(1, int(np.ceil(0.10 * int(mask.sum()))))
                            j_fac = len(
                                set(eb_raw_fac.nlargest(n10_fac).index)
                                & set(eb_cal_fac_r.nlargest(n10_fac).index)
                            ) / max(n10_fac, 1)
                            fac_rows.append(
                                {
                                    "facility": fac_name,
                                    "n": int(mask.sum()),
                                    "MAE_raw_hsm": round(mae_raw_fac, 4),
                                    "MAE_transfer_cal": round(mae_cal_fac, 4),
                                    "MAE_improvement": round(mae_raw_fac - mae_cal_fac, 4),
                                    "Capture_raw_10pct_within": round(cap_raw_fac["capture"], 4),
                                    "Capture_transfer_cal_10pct_within": round(cap_cal_fac["capture"], 4),
                                    "Capture_delta_within": round(
                                        float(cap_cal_fac["capture"] - cap_raw_fac["capture"]), 4
                                    ),
                                    "top10_jaccard_within": round(j_fac, 4),
                                }
                            )
                        if fac_rows:
                            metrics["eb_transfer_calibration"]["by_facility"] = fac_rows
                            metrics["eb_transfer_calibration"]["facility_note"] = (
                                "依路段／路口分開檢查 transfer-cal 是否只修計數尺度、"
                                "沒有靠單一設施池撐起全網改善。"
                            )
            # 機車池（主戰場）量化
            if "pct_motorcycle" in df.columns:
                moto_m = df["pct_motorcycle"].fillna(0).astype(float) >= 0.25
                if int(moto_m.sum()) >= 80:
                    cm_m = _capture_at(r_hsm.loc[moto_m], y114.loc[moto_m], 0.10)
                    n_m = max(1, int(np.ceil(0.10 * int(moto_m.sum()))))
                    top_m = r_hsm.loc[moto_m].nlargest(n_m).index
                    metrics["moto_pool_prediction"] = {
                        "n": int(moto_m.sum()),
                        "y114_share": round(
                            float(y114.loc[moto_m].sum() / max(float(y114.sum()), 1.0)), 4
                        ),
                        "Capture_10pct_within": round(cm_m["capture"], 4),
                        "AccHR_10pct_within": round(
                            float((y114.loc[top_m] > 0).mean()), 4
                        ),
                        "MAE_within": round(
                            float(np.mean(np.abs(y114.loc[moto_m] - eb_hsm.loc[moto_m]))), 4
                        ),
                        "note": (
                            "機車涉入≥25% 為永康主事故池；層內 Capture 低於全網混池屬預期"
                            "（同質池更難拉開）。工法亦多對準此池。"
                        ),
                    }
            # 稀疏條件特徵：多為事故組成占比，非氣象站／全時監測
            sparse_rows = []
            for c in (
                "pct_night",
                "pct_rain",
                "pct_poor_sight",
                "near_school",
                "ped_phase",
            ):
                if c not in df.columns:
                    continue
                s = df[c].fillna(0).astype(float)
                sparse_rows.append(
                    {
                        "feature": c,
                        "share_gt0": round(float((s > 0).mean()), 4),
                        "nunique": int(s.nunique(dropna=True)),
                        "mean_if_gt0": round(float(s[s > 0].mean()), 4)
                        if int((s > 0).sum())
                        else None,
                    }
                )
            if sparse_rows:
                metrics["sparse_feature_honesty"] = {
                    "features": sparse_rows,
                    "note": (
                        "夜間／雨等占比多數單元為 0（僅事故組成有紀錄時>0），"
                        "不可當全時天氣曝露。μ_after／Δ 已改為年化 HSM，不再用混期儲存值。"
                    ),
                }
            tc = metrics.get("eb_transfer_calibration") or {}
            mp = metrics.get("moto_pool_prediction") or {}
            # HSM Part C 管轄校正因子 C_x＝ΣN_obs/ΣN_pred（同設施／同期）
            # 誠實：本專案未把 C_x 乘回 SPF；地方適配改走 EB 轉移校正（112→113）。
            if "mu_nb" in df.columns:
                mu_cx = df["mu_nb"].fillna(0).astype(float)
                n_pred_cx = mu_cx * years
                y_obs_cx = y_train.astype(float)
                fac_cx = {}
                ut_col = (
                    df["unit_type"].astype(str)
                    if "unit_type" in df.columns
                    else pd.Series("segment", index=df.index)
                )
                for fac_name, mask in (
                    ("all", pd.Series(True, index=df.index)),
                    ("segment", ut_col != "intersection"),
                    ("intersection", ut_col == "intersection"),
                ):
                    if int(mask.sum()) < 20:
                        continue
                    den = float(n_pred_cx.loc[mask].sum())
                    num = float(y_obs_cx.loc[mask].sum())
                    fac_cx[fac_name] = {
                        "C_x": round(num / max(den, 1e-9), 4),
                        "n": int(mask.sum()),
                        "sum_obs_train": round(num, 2),
                        "sum_pred_train": round(den, 2),
                    }
                # 答案年診斷（非 HSM 訓練期 C_x；僅看年化 EB 對 114 的總量比）
                c_ans = round(
                    float(y114.sum()) / max(float(eb_hsm.sum()), 1e-9), 4
                )
                metrics["hsm_calibration_factor_honesty"] = {
                    "formula": "C_x = Σ N_observed / Σ N_predicted（HSM Part C；訓練期 Y=2）",
                    "by_facility_train": fac_cx,
                    "C_answer_year_eb_hsm": c_ans,
                    "applies_C_x_to_spf": False,
                    "local_adaptation": "eb_transfer_cal_112_to_113",
                    "note": (
                        "HSM 建議按設施算 C_x 並乘回 SPF；本專案 μ 未乘 C_x。"
                        "地方適配改用無 114 洩漏的 EB 線性轉移校正；"
                        "C_x≠1 表示 SPF 總量偏離永康觀測，解讀 Δ／μ 時需知情。"
                    ),
                }
                # 反事實：若按設施乘 C_x 再算年化 EB（不改上線排序；僅量化）
                c_seg = float((fac_cx.get("segment") or {}).get("C_x") or 1.0)
                c_int = float((fac_cx.get("intersection") or {}).get("C_x") or 1.0)
                is_int = ut_col == "intersection"
                mu_cx = mu_cx.copy()
                mu_fac = mu_cx.where(~is_int, mu_cx * c_int)
                mu_fac = mu_fac.where(is_int, mu_cx * c_seg)
                n_pred_fac = mu_fac * years
                w_fac = 1.0 / (1.0 + (1.0 / max(phi, 1e-9)) * n_pred_fac)
                eb_cx = (w_fac * n_pred_fac + (1.0 - w_fac) * y_obs_cx) / years
                r_cx = eb_cx / L
                mae_cx = float(np.mean(np.abs(y114.to_numpy(dtype=float) - eb_cx.to_numpy(dtype=float))))
                mae_raw = float(np.mean(np.abs(y114.to_numpy(dtype=float) - eb_hsm.to_numpy(dtype=float))))
                cap_cx = _capture_at(r_cx, y114, 0.10)
                cap_raw = _capture_at(r_hsm, y114, 0.10)
                n10 = max(1, int(np.ceil(0.10 * len(df))))
                j10 = len(set(r_hsm.nlargest(n10).index) & set(r_cx.nlargest(n10).index)) / max(
                    n10, 1
                )
                # 訓練期總量比應≈1（設施內 C_x 定義）
                train_ratio = {
                    "segment": round(
                        float(y_obs_cx.loc[~is_int].sum())
                        / max(float(n_pred_fac.loc[~is_int].sum()), 1e-9),
                        4,
                    ),
                    "intersection": round(
                        float(y_obs_cx.loc[is_int].sum())
                        / max(float(n_pred_fac.loc[is_int].sum()), 1e-9),
                        4,
                    ),
                }
                metrics["hsm_C_x_counterfactual"] = {
                    "C_segment": round(c_seg, 4),
                    "C_intersection": round(c_int, 4),
                    "MAE_raw_hsm": round(mae_raw, 4),
                    "MAE_C_x_eb": round(mae_cx, 4),
                    "MAE_delta": round(mae_raw - mae_cx, 4),
                    "Capture_raw_10pct": round(cap_raw["capture"], 6),
                    "Capture_C_x_10pct": round(cap_cx["capture"], 6),
                    "top10_jaccard_vs_raw": round(j10, 4),
                    "train_obs_over_pred_after_C_x": train_ratio,
                    "applied_in_production": False,
                    "note": (
                        "反事實：μ_cal=μ·C_facility 後重算 EB_annual vs y114。"
                        "訓練期設施總量比應≈1；若 MAE 改善但 top10 Jaccard 高，"
                        "表示 C_x 主修計數尺度、排序幾乎不變——上線可不重排。"
                        "仍未乘回正式 μ（正式路徑＝未校正 SPF＋轉移校正）。"
                    ),
                }
            # 推薦池是否集中在 PSI>0（改善潛力）
            if "recommend" in df.columns:
                rec_m2 = df["recommend"].fillna(False) == True
                psi_all = eb_hsm - (
                    df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else eb_hsm * 0
                )
                metrics["recommend_psi_enrichment"] = {
                    "n_recommend": int(rec_m2.sum()),
                    "psi_positive_share_recommend": round(
                        float((psi_all.loc[rec_m2] > 0).mean()), 4
                    )
                    if int(rec_m2.sum())
                    else None,
                    "psi_positive_share_y_pos": round(
                        float((psi_all.loc[y_train > 0] > 0).mean()), 4
                    )
                    if int((y_train > 0).sum())
                    else None,
                    "psi_positive_share_all": round(float((psi_all > 0).mean()), 4),
                    "note": (
                        "推薦池應遠高於全網 PSI>0 占比；代表改善清單對準超額期望，"
                        "而非零歷史／SPF 偏低點。"
                    ),
                }
                if {"p", "cmf"}.issubset(df.columns):
                    p_rec = df["p"].fillna(0).astype(float)
                    cmf_rec = df["cmf"].fillna(1).astype(float)
                    delta_raw = eb_hsm * p_rec * (1.0 - cmf_rec)
                    delta_cal = np.clip(
                        float(tc.get("intercept") or 0) + float(tc.get("slope") or 1) * eb_hsm,
                        0.0,
                        None,
                    ) * p_rec * (1.0 - cmf_rec)
                    rec_delta = rec_m2 & df["cmf"].notna()
                    if int(rec_delta.sum()) > 0:
                        raw_mean = float(delta_raw.loc[rec_delta].mean())
                        cal_mean = float(pd.Series(delta_cal, index=df.index).loc[rec_delta].mean())
                        raw_sum = float(delta_raw.loc[rec_delta].sum())
                        cal_sum = float(pd.Series(delta_cal, index=df.index).loc[rec_delta].sum())
                        metrics["transfer_cal_recommend_honesty"] = {
                            "n_recommend_with_cmf": int(rec_delta.sum()),
                            "mean_delta_raw": round(raw_mean, 4),
                            "mean_delta_transfer_cal": round(cal_mean, 4),
                            "mean_delta_ratio": round(cal_mean / max(raw_mean, 1e-9), 4),
                            "sum_delta_raw": round(raw_sum, 2),
                            "sum_delta_transfer_cal": round(cal_sum, 2),
                            "sum_delta_ratio": round(cal_sum / max(raw_sum, 1e-9), 4),
                            "note": (
                                "transfer-cal 若只近似平移／縮放 EB，推薦池 Δ 也只會同尺度調整；"
                                "不應被誤解為改變工法優先順序。"
                            ),
                        }
                        if "unit_type" in df.columns:
                            ut_rec = df["unit_type"].astype(str)
                            fac_rec = []
                            delta_cal_s = pd.Series(delta_cal, index=df.index)
                            for fac_name, mask in (
                                ("segment", ut_rec != "intersection"),
                                ("intersection", ut_rec == "intersection"),
                            ):
                                m = rec_delta & mask
                                if int(m.sum()) == 0:
                                    continue
                                raw_fac = float(delta_raw.loc[m].mean())
                                cal_fac = float(delta_cal_s.loc[m].mean())
                                fac_rec.append(
                                    {
                                        "facility": fac_name,
                                        "n": int(m.sum()),
                                        "mean_delta_raw": round(raw_fac, 4),
                                        "mean_delta_transfer_cal": round(cal_fac, 4),
                                        "mean_delta_ratio": round(cal_fac / max(raw_fac, 1e-9), 4),
                                        "sum_delta_raw": round(float(delta_raw.loc[m].sum()), 2),
                                        "sum_delta_transfer_cal": round(float(delta_cal_s.loc[m].sum()), 2),
                                    }
                                )
                            if fac_rec:
                                metrics["transfer_cal_recommend_honesty"]["by_facility"] = fac_rec
                        try:
                            df_budget = df.copy()
                            df_budget["delta_hsm"] = pd.Series(delta_cal, index=df.index).fillna(0).astype(float)
                            tiers = []
                            for budget_wan in (1000, 3000, 5000, 6800, 10000):
                                chosen_raw, d_raw, _, used_raw, _ = _pack_budget(
                                    df, budget_wan, sort_col="benefit_per_cost"
                                )
                                chosen_cal, d_cal, _, used_cal, _ = _pack_budget(
                                    df_budget, budget_wan, sort_col="benefit_per_cost"
                                )
                                inter = len(set(used_raw) & set(used_cal))
                                union = max(len(set(used_raw) | set(used_cal)), 1)
                                row = {
                                    "budget_wan": int(budget_wan),
                                    "n_raw": int(len(used_raw)),
                                    "n_transfer_cal": int(len(used_cal)),
                                    "jaccard_selected": round(inter / union, 4),
                                    "delta_raw": round(float(d_raw), 2),
                                    "delta_transfer_cal": round(float(d_cal), 2),
                                    "delta_ratio": round(
                                        float(d_cal) / max(float(d_raw), 1e-9), 4
                                    ),
                                }
                                if row["jaccard_selected"] < 0.9999:
                                    raw_map = {str(x.get("segment_id")): x for x in chosen_raw}
                                    cal_map = {str(x.get("segment_id")): x for x in chosen_cal}
                                    row["removed_ids"] = sorted(set(raw_map) - set(cal_map))[:5]
                                    row["added_ids"] = sorted(set(cal_map) - set(raw_map))[:5]
                                    row["removed_names"] = [
                                        (raw_map.get(sid) or {}).get("name") for sid in row["removed_ids"]
                                    ]
                                    row["added_names"] = [
                                        (cal_map.get(sid) or {}).get("name") for sid in row["added_ids"]
                                    ]
                                tiers.append(
                                    row
                                )
                            metrics["transfer_cal_budget_stability"] = {
                                "tiers": tiers,
                                "budget_wan": 6800,
                                "n_raw": next(
                                    (x["n_raw"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "n_transfer_cal": next(
                                    (x["n_transfer_cal"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "jaccard_selected": next(
                                    (x["jaccard_selected"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "delta_raw": next(
                                    (x["delta_raw"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "delta_transfer_cal": next(
                                    (x["delta_transfer_cal"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "delta_ratio": next(
                                    (x["delta_ratio"] for x in tiers if x["budget_wan"] == 6800), None
                                ),
                                "note": (
                                    "以 transfer-cal 後的 delta_hsm 重跑多個預算層級；"
                                    "若各 tier 的 Jaccard 都高，代表名單穩定，只是效益量級下修。"
                                ),
                            }
                        except Exception:
                            pass
            rpe = metrics.get("recommend_psi_enrichment") or {}
            usc = metrics.get("urban_screening_compare") or {}
            cxh = metrics.get("hsm_calibration_factor_honesty") or {}
            cx_all = ((cxh.get("by_facility_train") or {}).get("all") or {}).get("C_x")
            metrics["modeltruth_scorecard"] = {
                "Capture_hsm_10pct": metrics.get("Capture_hsm_annual_10pct"),
                "Capture_PSI_10pct": (metrics.get("screening_compare") or {}).get(
                    "Capture_PSI_10pct"
                ),
                "MAE_hsm_vs_y114": (metrics.get("eb_vs_y114") or {}).get("MAE"),
                "MAE_transfer_cal": tc.get("MAE_transfer_cal"),
                "recommend_mean_delta_transfer_cal": (
                    (metrics.get("transfer_cal_recommend_honesty") or {}).get("mean_delta_transfer_cal")
                ),
                "recommend_mean_delta_ratio_transfer_cal": (
                    (metrics.get("transfer_cal_recommend_honesty") or {}).get("mean_delta_ratio")
                ),
                "budget_6800_jaccard_transfer_cal": (
                    (metrics.get("transfer_cal_budget_stability") or {}).get("jaccard_selected")
                ),
                "budget_6800_delta_ratio_transfer_cal": (
                    (metrics.get("transfer_cal_budget_stability") or {}).get("delta_ratio")
                ),
                "MAE_transfer_cal_segment": next(
                    (
                        x.get("MAE_transfer_cal")
                        for x in (tc.get("by_facility") or [])
                        if x.get("facility") == "segment"
                    ),
                    None,
                ),
                "MAE_transfer_cal_intersection": next(
                    (
                        x.get("MAE_transfer_cal")
                        for x in (tc.get("by_facility") or [])
                        if x.get("facility") == "intersection"
                    ),
                    None,
                ),
                "MAE_urban": urb.get("MAE"),
                "AccHR_10pct": ((metrics.get("AccHR_by_eb") or {}).get("AccHR_10pct") or {}).get(
                    "rate"
                ),
                "top10_FP_rate": (fp.get("top10_by_eb") or {}).get("FP_rate_y114_zero"),
                "k_stored": od.get("k_stored"),
                "k_pearson_approx_1": od.get("k_pearson_approx_1"),
                "budget_6800_lift_vs_hotspot": lift6800,
                "missed_y114_top10_share": mh.get("missed_share_of_y114_top10"),
                "legacy_over_hsm_ratio": lg.get("legacy_over_hsm_mean_ratio"),
                "spf_share_recommend": (pdh.get("spf_share_of_eb") or {}).get("recommend_mean"),
                "cmf_mean": cmf_a.get("cmf_mean"),
                "mean_reduction_rate": cmf_a.get("mean_reduction_rate"),
                "mean_delta_hsm": cmf_a.get("mean_delta"),
                "moto_y114_share": mp.get("y114_share"),
                "moto_Capture_within": mp.get("Capture_10pct_within"),
                "psi_positive_urban": usc.get("psi_positive_share"),
                "psi_positive_recommend": rpe.get("psi_positive_share_recommend"),
                "has_aadt": (metrics.get("exposure_data_gap") or {}).get("has_aadt"),
                "has_p": "p" in df.columns,
                "has_cmf": "cmf" in df.columns,
                "has_cost": "cost" in df.columns,
                "spf_constant": (metrics.get("pack_model_honesty") or {}).get("spf_constant"),
                "stored_eb_matches_hsm_legacy": (metrics.get("pack_model_honesty") or {}).get(
                    "stored_eb_matches_hsm_legacy"
                ),
                "C_x_train_all": cx_all,
                "C_answer_year_eb_hsm": cxh.get("C_answer_year_eb_hsm"),
                "applies_C_x_to_spf": cxh.get("applies_C_x_to_spf"),
                "MAE_C_x_eb": (metrics.get("hsm_C_x_counterfactual") or {}).get("MAE_C_x_eb"),
                "MAE_C_x_delta": (metrics.get("hsm_C_x_counterfactual") or {}).get("MAE_delta"),
                "Capture_C_x_10pct": (metrics.get("hsm_C_x_counterfactual") or {}).get(
                    "Capture_C_x_10pct"
                ),
                "C_x_top10_jaccard": (metrics.get("hsm_C_x_counterfactual") or {}).get(
                    "top10_jaccard_vs_raw"
                ),
                "note": (
                    "modeltruth 關鍵數字一覽；MAE_transfer_cal＝無答案年洩漏校正；"
                    "Δ／PSI 為年化尺度；C_x 反事實見 MAE_C_x_*（未乘回正式 SPF）。不以 R²。"
                ),
            }
            # 一致性自我檢查（迴圈 tick 用）
            tc2 = metrics.get("eb_transfer_calibration") or {}
            fac = metrics.get("Capture_by_facility") or {}
            flag_j = None
            if "in_model_top10" in df.columns and "in_model_top10_legacy" in df.columns:
                a = set(df.index[df["in_model_top10"].astype(bool)])
                b = set(df.index[df["in_model_top10_legacy"].astype(bool)])
                flag_j = round(len(a & b) / max(len(a | b), 1), 4)
            metrics["top10_flag_honesty"] = {
                "n_top10": int(df["in_model_top10"].astype(bool).sum())
                if "in_model_top10" in df.columns
                else None,
                "jaccard_vs_legacy_flag": flag_j
                if flag_j is not None
                else df.attrs.get("in_model_top10_jaccard_vs_legacy"),
                "score": "r_hsm",
                "note": (
                    "in_model_top10 於載入時依 r_hsm 重算；"
                    "與舊混期旗標 Jaccard 極高表示地圖標記幾乎不變。"
                ),
            }
            # 向量化公式稽核（避免每次 meta 跑 500 列 row_formulas）
            formula_ok = None
            formula_detail: dict = {}
            try:
                mu_v = df["mu_nb"].fillna(0).astype(float) if "mu_nb" in df.columns else None
                if mu_v is not None:
                    psi_live_v = eb_hsm - mu_v
                    psi_max_err = (
                        float((df["psi"].fillna(0).astype(float) - psi_live_v).abs().max())
                        if "psi" in df.columns
                        else None
                    )
                    k_v = 1.0 / max(phi, 1e-9)
                    w_leg = 1.0 / (1.0 + k_v * mu_v)
                    eb_leg_live = eb_hsm if v2 else w_leg * mu_v + (1.0 - w_leg) * y_train.astype(float)
                    eb_stored_v = (
                        df["eb"].fillna(0).astype(float)
                        if "eb" in df.columns
                        else None
                    )
                    eb_max_err = (
                        float((eb_stored_v - eb_leg_live).abs().max())
                        if eb_stored_v is not None
                        else None
                    )
                    mu_nunique = int(mu_v.round(8).nunique(dropna=True))
                    spf_constant = bool(mu_nunique <= 1)
                    # 儲存 eb 是否近似 0.5·μ+0.5·y_train（非 HSM w）
                    blend_err = None
                    if eb_stored_v is not None:
                        blend = 0.5 * mu_v + 0.5 * y_train.astype(float)
                        blend_err = float((eb_stored_v - blend).abs().mean())
                    formula_ok = bool(
                        (psi_max_err is not None and psi_max_err < 1e-5)
                        and (eb_max_err is not None and eb_max_err < 1e-5)
                        and (not spf_constant)
                    )
                    formula_detail = {
                        "psi_max_abs_err": round(psi_max_err, 9)
                        if psi_max_err is not None
                        else None,
                        "eb_legacy_max_abs_err": round(eb_max_err, 9)
                        if eb_max_err is not None
                        else None,
                        "mu_nunique": mu_nunique,
                        "spf_constant": spf_constant,
                        "stored_eb_vs_half_blend_mae": round(blend_err, 4)
                        if blend_err is not None
                        else None,
                        "n_checked": int(len(df)),
                        "note": (
                            "formula_ok 要求：PSI 年化正確、儲存 eb≈HSM legacy 混期式、"
                            "且 SPF μ 非全域常數。常數 μ／半半混合 eb＝專案包退化，非永康正式模型。"
                        ),
                    }
                    # 當 w 很小／μ 幾乎無空間變異時，EB 排序會塌成純歷史
                    w_v = 1.0 / (1.0 + k_v * (mu_v * years))
                    r_hist_v = y_train.astype(float) / L
                    cap_hist = _capture_at(r_hist_v, y114, 0.10)
                    cap_hsm_v = _capture_at(r_hsm, y114, 0.10)
                    n10_v = max(1, int(np.ceil(0.10 * len(df))))
                    j_hist = len(
                        set(r_hsm.nlargest(n10_v).index) & set(r_hist_v.nlargest(n10_v).index)
                    ) / max(n10_v, 1)
                    try:
                        rho_hist = float(
                            pd.Series(r_hsm).rank(method="average").corr(
                                pd.Series(r_hist_v).rank(method="average"), method="spearman"
                            )
                        )
                    except Exception:
                        rho_hist = None
                    collapses = bool(
                        spf_constant
                        or (float(w_v.mean()) < 0.08 and (rho_hist is not None and rho_hist > 0.99))
                        or (j_hist >= 0.999 and abs(cap_hsm_v["capture"] - cap_hist["capture"]) < 1e-9)
                    )
                    mu_by_fac = []
                    if "unit_type" in df.columns:
                        for ut, gix in df.groupby(df["unit_type"].astype(str)).groups.items():
                            mu_by_fac.append(
                                {
                                    "unit_type": str(ut),
                                    "n": int(len(gix)),
                                    "mu_mean": round(float(mu_v.loc[gix].mean()), 4),
                                    "mu_nunique": int(mu_v.loc[gix].round(6).nunique()),
                                }
                            )
                    spf_facility_only = bool(
                        (not spf_constant)
                        and mu_nunique <= 4
                        and all(int(x.get("mu_nunique") or 0) <= 1 for x in mu_by_fac)
                        and len(mu_by_fac) >= 1
                    )
                    # 訓練年洩漏：y_train 是否把答案年（常為 114）算進去
                    y112 = df["y_112"].fillna(0).astype(float) if "y_112" in df.columns else None
                    y113 = df["y_113"].fillna(0).astype(float) if "y_113" in df.columns else None
                    y114_v = y114
                    y115_v = (
                        df["y_115"].fillna(0).astype(float) if "y_115" in df.columns else None
                    )
                    yt_v = y_train.astype(float)
                    train_eq_112_113 = None
                    train_eq_112_113_114 = None
                    if y112 is not None and y113 is not None:
                        train_eq_112_113 = bool(
                            float((yt_v - sum(df[c].fillna(0).astype(float) for c in ("y_110", "y_111", "y_112", "y_113") if c in df.columns)).abs().max()) < 1e-6
                        )
                        train_eq_112_113_114 = bool(
                            float((yt_v - (y112 + y113 + y114_v)).abs().max()) < 1e-6
                        )
                    predict_year_empty = bool(
                        y115_v is not None and float(y115_v.sum()) <= 0
                    )
                    label_in_train = bool(train_eq_112_113_114 and not train_eq_112_113)
                    metrics["pack_model_honesty"] = {
                        "n_segments": int(len(df)),
                        "has_p": "p" in df.columns,
                        "has_cmf": "cmf" in df.columns,
                        "has_cost": "cost" in df.columns,
                        "spf_constant": spf_constant,
                        "spf_facility_only": spf_facility_only,
                        "mu_nunique": mu_nunique,
                        "mu_mean": round(float(mu_v.mean()), 4),
                        "mu_by_facility": mu_by_fac,
                        "w_hsm_mean": round(float(w_v.mean()), 4),
                        "w_hsm_p50": round(float(w_v.median()), 4),
                        "stored_eb_matches_hsm_legacy": bool(
                            eb_max_err is not None and eb_max_err < 1e-5
                        ),
                        "stored_eb_vs_half_blend_mae": round(blend_err, 4)
                        if blend_err is not None
                        else None,
                        "Capture_hsm_10pct": round(cap_hsm_v["capture"], 6),
                        "Capture_pure_history_10pct": round(cap_hist["capture"], 6),
                        "top10_jaccard_vs_history": round(j_hist, 4),
                        "spearman_r_hsm_vs_history": _finite(rho_hist, 6),
                        "eb_collapses_to_history": collapses,
                        "y_train_equals_112_113": train_eq_112_113,
                        "y_train_equals_112_113_114": train_eq_112_113_114,
                        "label_year_in_train": label_in_train,
                        "predict_year_y115_empty": predict_year_empty,
                        "sum_y114": round(float(y114_v.sum()), 2),
                        "sum_y115": round(float(y115_v.sum()), 2) if y115_v is not None else None,
                        "MAE_hsm": (metrics.get("eb_vs_y114") or {}).get("MAE"),
                        "MAE_transfer_cal": (metrics.get("eb_transfer_calibration") or {}).get(
                            "MAE_transfer_cal"
                        ),
                        "note": (
                            "專案包誠實檢查：缺 p/cmf/cost 則無法做工法Δ／預算打包；"
                            "若 SPF 僅設施別平均（路口／路段各一常數），或 y_train 含 114 而 115 全空，"
                            "則 Capture@y114 會偏樂觀／EB 排序近似純歷史，不可當正式預測增益。"
                        ),
                    }
                    # 無洩漏反事實：只用 112–113 估設施別 μ、EB，再對 114 評測
                    if label_in_train and y112 is not None and y113 is not None:
                        yt2 = y112 + y113
                        mu_nl = mu_v.copy()
                        if "unit_type" in df.columns:
                            for _ut, gix in df.groupby(df["unit_type"].astype(str)).groups.items():
                                mu_nl.loc[gix] = float(yt2.loc[gix].mean() / 2.0)
                        n_pred_nl = mu_nl * 2.0
                        w_nl = 1.0 / (1.0 + k_v * n_pred_nl)
                        eb_nl = (w_nl * n_pred_nl + (1.0 - w_nl) * yt2) / 2.0
                        r_nl = eb_nl / L
                        r_hist2 = yt2 / L
                        cap_nl = _capture_at(r_nl, y114, 0.10)
                        cap_h2 = _capture_at(r_hist2, y114, 0.10)
                        met_nl = _count_metrics(y114, eb_nl)
                        met_cur = _count_metrics(y114, eb_hsm)
                        metrics["label_leak_counterfactual"] = {
                            "train": "112+113 only",
                            "label": "y_114",
                            "spf": "facility_mean_from_train",
                            "Capture_noleak_10pct": round(cap_nl["capture"], 6),
                            "Capture_history112_113_10pct": round(cap_h2["capture"], 6),
                            "Capture_current_leaked_10pct": round(cap_hsm_v["capture"], 6),
                            "Capture_inflation_vs_noleak": round(
                                float(cap_hsm_v["capture"] - cap_nl["capture"]), 6
                            ),
                            "MAE_noleak": met_nl.get("MAE"),
                            "MAE_current_leaked": met_cur.get("MAE"),
                            "mu_noleak_by_facility": [
                                {
                                    "unit_type": str(ut),
                                    "n": int(len(gix)),
                                    "mu_mean": round(float(mu_nl.loc[gix].mean()), 4),
                                }
                                for ut, gix in df.groupby(df["unit_type"].astype(str)).groups.items()
                            ]
                            if "unit_type" in df.columns
                            else [],
                            "note": (
                                "把 114 移出訓練後重算；若 current Capture 明顯高於 noleak，"
                                "代表現況數字吃到答案年洩漏，不能當真實預測力。"
                            ),
                        }
                        metrics["pack_model_honesty"]["Capture_noleak_10pct"] = round(
                            cap_nl["capture"], 6
                        )
                        metrics["pack_model_honesty"]["Capture_inflation_vs_noleak"] = round(
                            float(cap_hsm_v["capture"] - cap_nl["capture"]), 6
                        )
                        metrics["pack_model_honesty"]["MAE_noleak"] = met_nl.get("MAE")
            except Exception:
                formula_ok = False
            cons = {
                "formula_audit_ok": formula_ok,
                "formula_audit_detail": formula_detail,
                "capture_hsm_vs_map_legacy_absdiff": round(
                    abs(
                        float(metrics.get("Capture_hsm_annual_10pct") or 0)
                        - float(capture.get("Capture_model_10pct") or 0)
                    ),
                    6,
                ),
                "facility_uses_r_hsm": (fac.get("intersection") or {}).get("score") == "r_hsm",
                "screening_uses_r_hsm": "r_hsm" in str(
                    (metrics.get("screening_compare") or {}).get("score") or ""
                ),
                "mae_transfer_improves": bool(
                    (tc2.get("MAE_transfer_cal") is not None)
                    and (tc2.get("MAE_raw_hsm") is not None)
                    and (tc2["MAE_transfer_cal"] < tc2["MAE_raw_hsm"])
                ),
                "recommend_psi_enriched": bool(
                    ((metrics.get("recommend_psi_enrichment") or {}).get("psi_positive_share_recommend") or 0)
                    > 0.7
                ),
                "mean_delta_hsm_positive": bool(
                    ((metrics.get("cmf_recommend_audit") or {}).get("mean_delta") or 0) > 0
                ),
                "top10_flag_r_hsm": (metrics.get("top10_flag_honesty") or {}).get("score") == "r_hsm",
                "discloses_C_x_not_applied": cxh.get("applies_C_x_to_spf") is False,
                "spf_not_constant": not bool(
                    (metrics.get("pack_model_honesty") or {}).get("spf_constant")
                ),
                "eb_not_history_collapse": not bool(
                    (metrics.get("pack_model_honesty") or {}).get("eb_collapses_to_history")
                ),
                "spf_not_facility_only": not bool(
                    (metrics.get("pack_model_honesty") or {}).get("spf_facility_only")
                ),
                "label_year_not_in_train": not bool(
                    (metrics.get("pack_model_honesty") or {}).get("label_year_in_train")
                ),
                "note": (
                    "全通過＝年化尺度與關鍵誠實條件一致；地圖 Capture 可與 HSM 略有差（混期 r）；"
                    "C_x 已揭露且未偽稱已乘回 SPF；spf_not_constant＝μ 非全域常數；"
                    "eb_not_history_collapse＝EB 排序未塌成純歷史；"
                    "spf_not_facility_only＝μ 不是只靠路口／路段兩個常數；"
                    "label_year_not_in_train＝y_train 未把 114 當訓練。"
                ),
            }
            bool_keys = (
                "formula_audit_ok",
                "facility_uses_r_hsm",
                "screening_uses_r_hsm",
                "mae_transfer_improves",
                "recommend_psi_enriched",
                "mean_delta_hsm_positive",
                "top10_flag_r_hsm",
                "discloses_C_x_not_applied",
                "spf_not_constant",
                "eb_not_history_collapse",
                "spf_not_facility_only",
                "label_year_not_in_train",
            )
            # 缺 CMF／成本的專案包：Δ／推薦 PSI 條件不強制（避免假紅燈掩蓋真正公式問題）
            if not (("cmf" in df.columns) and ("p" in df.columns)):
                bool_keys = tuple(
                    k
                    for k in bool_keys
                    if k not in ("recommend_psi_enriched", "mean_delta_hsm_positive")
                )
            cons["all_ok"] = all(bool(cons.get(k)) for k in bool_keys)
            cons["required_keys"] = list(bool_keys)
            metrics["modeltruth_consistency"] = cons
            # PSI 定義誠實：系統 psi＝EB_hsm_annual−μ（相對 SPF 超額），不是 EB−觀測
            try:
                mu_v = df["mu_nb"].fillna(0).astype(float)
                y_v = df["y_train"].fillna(0).astype(float)
                eb_a = df["eb_hsm_annual"].fillna(0).astype(float) if "eb_hsm_annual" in df.columns else None
                psi_v = df["psi"].fillna(0).astype(float) if "psi" in df.columns else None
                if eb_a is not None and psi_v is not None:
                    psi_spf = eb_a - mu_v
                    psi_obs = eb_a - (y_v / years)
                    # 觀測超額（y/Y−EB）與 SPF 超額（EB−μ）符號常相反，但 top10% 排序可能仍接近
                    obs_excess = (y_v / years) - eb_a
                    n_all = len(df)
                    k10 = max(1, int(np.ceil(0.10 * n_all)))
                    y114 = (
                        df["y_114"].fillna(0).astype(float)
                        if "y_114" in df.columns
                        else pd.Series(0.0, index=df.index)
                    )
                    den114 = float(y114.sum()) or 1.0

                    def _cap_by(score: pd.Series) -> float:
                        top_idx = score.fillna(0).nlargest(k10).index
                        return float(y114.loc[top_idx].sum()) / den114

                    r_score = (
                        df["r_hsm"].fillna(0).astype(float)
                        if "r_hsm" in df.columns
                        else df["r"].fillna(0).astype(float)
                        if "r" in df.columns
                        else psi_v
                    )
                    metrics["psi_definition_honesty"] = {
                        "definition": "EB_hsm_annual - mu_nb",
                        "meaning": "相對 SPF 預測的超額（非觀測殘差）",
                        "not_definition": "y_train/years - EB_hsm_annual",
                        "mae_vs_eb_minus_mu": round(float((psi_v - psi_spf).abs().mean()), 8),
                        "corr_vs_eb_minus_obs": round(
                            float(np.corrcoef(psi_v, psi_obs)[0, 1]), 4
                        )
                        if float(np.std(psi_v)) > 0 and float(np.std(psi_obs)) > 0
                        else None,
                        "corr_vs_obs_minus_eb": round(
                            float(np.corrcoef(psi_v, obs_excess)[0, 1]), 4
                        )
                        if float(np.std(psi_v)) > 0 and float(np.std(obs_excess)) > 0
                        else None,
                        "share_psi_positive": round(float((psi_v > 0).mean()), 4),
                        "share_obs_excess_positive": round(float((obs_excess > 0).mean()), 4),
                        "Capture_10pct_r_hsm": round(_cap_by(r_score), 6),
                        "Capture_10pct_psi": round(_cap_by(psi_v), 6),
                        "Capture_10pct_obs_excess": round(_cap_by(obs_excess), 6),
                        "note": (
                            "正 PSI 表示 EB 高於 SPF μ；正「觀測超額」表示觀測高於 EB。"
                            "兩者正占比常相反，但 top10% Capture 可能接近 r_hsm——"
                            "仍須標明定義，勿把 psi 說成觀測殘差。"
                        ),
                    }
                    if metrics.get("modeltruth_scorecard") is not None:
                        metrics["modeltruth_scorecard"]["psi_definition"] = "EB_hsm_annual-mu"
                        metrics["modeltruth_scorecard"]["psi_positive_share"] = round(
                            float((psi_v > 0).mean()), 4
                        )
                        metrics["modeltruth_scorecard"]["psi_obs_excess_positive_share"] = round(
                            float((psi_obs > 0).mean()), 4
                        )
            except Exception:
                pass
            # scorecard 建於 pack_model_honesty 之前，這裡回填
            pmh = metrics.get("pack_model_honesty") or {}
            if metrics.get("modeltruth_scorecard") is not None:
                metrics["modeltruth_scorecard"]["spf_constant"] = pmh.get("spf_constant")
                metrics["modeltruth_scorecard"]["stored_eb_matches_hsm_legacy"] = pmh.get(
                    "stored_eb_matches_hsm_legacy"
                )
                metrics["modeltruth_scorecard"]["pack_model_honesty"] = {
                    "spf_constant": pmh.get("spf_constant"),
                    "spf_facility_only": pmh.get("spf_facility_only"),
                    "eb_collapses_to_history": pmh.get("eb_collapses_to_history"),
                    "label_year_in_train": pmh.get("label_year_in_train"),
                    "predict_year_y115_empty": pmh.get("predict_year_y115_empty"),
                    "mu_nunique": pmh.get("mu_nunique"),
                    "mu_by_facility": pmh.get("mu_by_facility"),
                    "w_hsm_mean": pmh.get("w_hsm_mean"),
                    "Capture_pure_history_10pct": pmh.get("Capture_pure_history_10pct"),
                    "top10_jaccard_vs_history": pmh.get("top10_jaccard_vs_history"),
                    "has_p": pmh.get("has_p"),
                    "has_cmf": pmh.get("has_cmf"),
                    "has_cost": pmh.get("has_cost"),
                    "stored_eb_vs_half_blend_mae": pmh.get("stored_eb_vs_half_blend_mae"),
                }
                metrics["modeltruth_scorecard"]["eb_collapses_to_history"] = pmh.get(
                    "eb_collapses_to_history"
                )
                metrics["modeltruth_scorecard"]["spf_facility_only"] = pmh.get(
                    "spf_facility_only"
                )
                metrics["modeltruth_scorecard"]["label_year_in_train"] = pmh.get(
                    "label_year_in_train"
                )
                llc = metrics.get("label_leak_counterfactual") or {}
                if llc:
                    metrics["modeltruth_scorecard"]["Capture_noleak_10pct"] = llc.get(
                        "Capture_noleak_10pct"
                    )
                    metrics["modeltruth_scorecard"]["Capture_inflation_vs_noleak"] = llc.get(
                        "Capture_inflation_vs_noleak"
                    )
                    metrics["modeltruth_scorecard"]["MAE_noleak"] = llc.get("MAE_noleak")
                # 有洩漏時，consistency 必須標示「未通過無洩漏條件」
                if pmh.get("label_year_in_train"):
                    metrics["modeltruth_consistency"]["noleak_metrics_available"] = bool(llc)
                    metrics["modeltruth_consistency"]["capture_inflation_disclosed"] = bool(
                        llc.get("Capture_inflation_vs_noleak") is not None
                    )
        except Exception:
            pass
    except Exception:
        metrics["calibration_by_eb_decile"] = []
    return {"capture": capture, "sensitivity": sensitivity, "metrics": metrics}


def improve_text(row) -> dict:
    """回傳完整建議更改方案（short／plan／scheme／steps／phases／formula）。"""
    treat = str(row.get("treatment") or "")
    plan = str(row.get("action_plan") or "").strip()
    short = str(row.get("treatment_short") or "").strip() or (treat.split("｜")[0].strip() if treat else "")
    place = place_label(row)
    kind = "交叉口" if str(row.get("unit_type") or "") == "intersection" else "路段"
    reasons = format_reasons(row.get("reasons"))
    fx = row_formulas(row)

    if str(row.get("road_class") or "") == "快速／聯外":
        steps = [
            f"現況：「{place}」屬高快速／聯外；HSM 需獨立 freeway SPF，不宜用市區幹道模型解讀工法",
            f"訓練／答案年：{train_label_of(row)}＝{train_counts_of(row)}；114＝{int(row.get('y_114') or 0)}",
            f"即時驗算：{fx['formulas']['EB']}（僅供對照，不作工法依據）",
            "決策：標註為已知限制；建議另案以高快速／匝道 SPF 或公路總局資料處理",
        ]
        return {
            "short": "高快速限制｜不解讀工法",
            "plan": plan or "高快速／聯外需獨立 SPF，本專案市區模型不作工法解讀",
            "scheme": "；".join(steps),
            "steps": steps,
            "phases": {"診斷": steps[0], "現況": steps[1], "預測": steps[2], "定案": steps[3]},
            "formula": fx,
        }
    if int(row.get("sample_insufficient", 0) or 0) == 1 or "樣本不足" in treat:
        steps = [
            f"現況：訓練期件數偏少（{train_label_of(row)}＝{train_counts_of(row)}），資料不足以解讀工法",
            "勘查：確認視距、號誌時相、機車待轉／左轉動線與路面標線",
            f"即時驗算：{fx['formulas']['EB']}；暫不列施工項",
            "決策：補足觀測或現場確認後再評估是否納入改善清單",
        ]
        return {
            "short": "樣本不足｜先勘查",
            "plan": plan or "件數偏少，建議先現場勘查，暫不建議施工項目",
            "scheme": "；".join(steps),
            "steps": steps,
            "phases": {
                "診斷": steps[0],
                "勘查": steps[1],
                "預測": steps[2],
                "定案": steps[3],
            },
            "formula": fx,
        }
    if "不建議" in treat:
        steps = [
            f"現況：「{place}」風險排序偏高，但型態條件不符既有工法庫",
            f"原因摘要：{reasons}",
            "勘查：現場確認後再決定是否另案處理",
            f"即時驗算：{fx['formulas']['PSI']}；暫不套用 CMF",
        ]
        return {
            "short": short or "暫不建議施工",
            "plan": plan or "型態條件不符既有工法，建議現場勘查後再決策",
            "scheme": "；".join(steps),
            "steps": steps,
            "phases": {"診斷": steps[0], "原因": steps[1], "勘查": steps[2], "預測": steps[3]},
            "formula": fx,
        }

    body = plan if plan.startswith("計畫") else (plan or short or treat)
    companion = ""
    if "配套" in treat:
        companion = treat.split("配套", 1)[-1].lstrip("可再評估：： ").strip()
        if companion.endswith("。"):
            companion = companion[:-1]
    if "配套可再評估" in body:
        parts = body.split("配套可再評估", 1)
        body = parts[0].rstrip("；; ").strip()
        if not companion and len(parts) > 1:
            companion = parts[1].lstrip("：: ").strip()

    action = body
    for prefix in ("計畫：", "計畫:"):
        if action.startswith(prefix):
            action = action[len(prefix) :].strip()
            break
    action = action.replace("「該交叉路口」", f"「{place}」").replace("該交叉路口", place)

    cost_lv = str(row.get("cost_level") or "—")
    cost_wan = int(row.get("cost") or 0)
    cost_txt = f"{cost_lv}（示意約 {cost_wan} 萬）" if cost_wan else f"{cost_lv}（示意）"

    survey = [
        "視距與號誌時相是否足夠",
        "機車待轉／左轉專用空間與標線可行性",
        "用地與既有設施衝突",
        "施工期間交通維持方案",
    ]
    steps = [
        f"① 診斷：「{place}」{kind}｜可能原因：{reasons}",
        f"② 主工法：採「{short or '對應改善工法'}」— {action}",
    ]
    if companion:
        steps.append(f"③ 配套：{companion}")
    else:
        steps.append("③ 配套：依現場評估速限／標線／照明是否加做")
    steps.append(
        f"④ 即時預測：{fx['formulas']['EB']}；{fx['formulas']['CMF']}；"
        f"預期年化 {fx['eb_hsm_annual']:.4f} → {fx['mu_after']:.4f}"
        f"（約少 {fx['delta']:.4f} 件；轉移校正少 {fx.get('delta_transfer_cal', fx['delta']):.4f}）"
        f"｜成本 {cost_txt}"
    )
    steps.append(
        f"⑤ 單位風險：{fx['formulas']['r']}｜超額：{fx['formulas']['PSI']}"
    )
    steps.append("⑥ 勘查清單：" + "；".join(survey))
    steps.append("⑦ 定案條件：現場可行且用地／號誌無重大衝突後納入預算改善清單（CMF 僅排序參考、非保證）")

    phases = {
        "診斷": steps[0],
        "主工法": steps[1],
        "配套": steps[2],
        "即時預測": steps[3],
        "風險指標": steps[4],
        "勘查": steps[5],
        "定案": steps[6],
    }
    plan_out = (
        f"於「{place}」辦理「{short}」：{action}"
        + (f"；配套 {companion}" if companion else "")
        + f"（即時 CMF 預測約少 {fx['delta']:.4f} 件，成本 {cost_txt}；僅排序參考）"
    )
    return {
        "short": short or treat.split("｜")[0],
        "plan": plan_out,
        "scheme": "；".join(steps),
        "steps": steps,
        "phases": phases,
        "formula": fx,
        "cost_level": cost_lv,
        "cost_wan": cost_wan,
        "expected_delta": fx["delta"],
        "eb_before": fx["eb_hsm_annual"],
        "eb_after": fx["mu_after"],
    }


@_cached_until_cleared
def load_bundle() -> dict:
    from web.cities import city_paths

    paths = city_paths()
    risk_dir = paths["risk"]
    feat_dir = paths["features"]
    if not (risk_dir / "segment_cards.json").exists():
        raise FileNotFoundError(f"資料包缺少 segment_cards.json：{risk_dir}")
    cards = pd.read_json(risk_dir / "segment_cards.json")
    segs = pd.read_parquet(feat_dir / "segments.parquet")
    if "wkt" not in segs.columns:
        raise FileNotFoundError("segments missing wkt")
    segs = segs.copy()
    segs["geometry"] = segs["wkt"].map(wkt.loads)
    segs["lat"] = segs["geometry"].map(lambda g: g.centroid.y)
    segs["lon"] = segs["geometry"].map(lambda g: g.centroid.x)
    id_col = "unit_id" if "unit_id" in segs.columns else "segment_id"
    segs["segment_id"] = segs[id_col]
    # 交叉口先用原始 OSM 路名；無名路段稍後再補顯示名（避免「近…」污染交界名）
    jmap = build_junction_name_map(segs)
    segs["junction_name"] = segs["segment_id"].map(lambda s: jmap.get(str(s), ""))
    segs = fill_blank_segment_names(segs)
    df = cards.merge(
        segs[["segment_id", "lat", "lon", "wkt", "junction_name", "name"]].rename(
            columns={"name": "name_filled"}
        ),
        on="segment_id",
        how="left",
    )
    if "junction_name" not in df.columns:
        df["junction_name"] = ""
    else:
        df["junction_name"] = df["junction_name"].fillna("")
    # cards 內空白／佔位名稱改用補完的路名
    if "name" not in df.columns:
        df["name"] = ""
    card_nm = df["name"].fillna("").astype(str).str.strip()
    filled_nm = df["name_filled"].fillna("").astype(str).str.strip()
    # 路口_* 仍留給 junction_name；僅空白／未知路段覆寫
    use_filled = ((card_nm == "") | (card_nm == "（未知名路段）")) & (filled_nm != "")
    df.loc[use_filled, "name"] = filled_nm[use_filled]
    df = df.drop(columns=["name_filled"], errors="ignore")
    # risk／features 來自不同版本時會有對不到路網的單元：排除並標示，不要讓空值弄壞整頁
    orphan = df["lat"].isna()
    n_orphan = int(orphan.sum())
    if n_orphan:
        df = df[~orphan].reset_index(drop=True)

    feat_path = feat_dir / "segment_features.parquet"
    if feat_path.exists():
        full = pd.read_parquet(feat_path)
        extra_cols = [
            "y_110",
            "y_111",
            "y_112",
            "y_113",
            "y_114",
            "y_115",
            "y_train",
            "near_school",
            "unit_type",
            "road_class",
            "degree_proxy",
            "bearing",
            "pct_rain",
            "pct_car",
            "pct_intersection",
            "pct_motorcycle",
            "pct_pedestrian",
            "pct_sideswipe",
            "pct_rear_end",
            "pct_angle",
            "pct_other_crash",
            "pct_night",
            "pct_no_signal",
            "pct_poor_sight",
            "ped_phase",
            "severity_train",
            "severity_114",
            "ix_density_per_km",
            "lanes",
            "oneway",
            "speed_median",
            "length_m",
        ]
        extra = ["segment_id"] + [c for c in extra_cols if c in full.columns]
        df = df.merge(full[extra], on="segment_id", how="left", suffixes=("", "_f"))
        if "unit_type_f" in df.columns and ("unit_type" not in df.columns or df["unit_type"].isna().all()):
            df["unit_type"] = df["unit_type_f"]
        # 答案年／標籤複本不得當特徵：合併後 _f 重複欄直接丟棄
        leak_drop = [
            c
            for c in ("y_114_f", "severity_114_f", "y_115_f")
            if c in df.columns
        ]
        if leak_drop:
            df = df.drop(columns=leak_drop)
            df.attrs["label_year_dupes_dropped"] = leak_drop

    capture = json.loads((risk_dir / "capture.json").read_text(encoding="utf-8"))
    missed = json.loads((risk_dir / "missed_case.json").read_text(encoding="utf-8"))
    budgets = json.loads((risk_dir / "budget_lists.json").read_text(encoding="utf-8"))
    versions = {}
    if (risk_dir / "run_versions.json").exists():
        versions = json.loads((risk_dir / "run_versions.json").read_text(encoding="utf-8"))
    snap = {}
    if (feat_dir / "snap_meta.json").exists():
        snap = json.loads((feat_dir / "snap_meta.json").read_text(encoding="utf-8"))
    sensitivity = {}
    if (risk_dir / "sensitivity.json").exists():
        sensitivity = json.loads((risk_dir / "sensitivity.json").read_text(encoding="utf-8"))

    # 件數＜5 不解讀原因／工法（舊版縣市 pack 曾用＜3，讀取時統一成公開揭露的門檻）
    if {"y_train", "recommend"} <= set(df.columns):
        few = df["y_train"].fillna(0).astype(float) < 5
        df["sample_insufficient"] = few.astype(int)
        df.loc[few, "recommend"] = False

    # HSM Ch12 市區幹道 SPF ≠ Ch18 freeway／ramp；快速／聯外不作市區工法推薦
    if "road_class" in df.columns and "recommend" in df.columns:
        fw_mask = df["road_class"].astype(str) == "快速／聯外"
        n_fw_rec = int((fw_mask & df["recommend"].fillna(False).astype(bool)).sum())
        if n_fw_rec or fw_mask.any():
            df.loc[fw_mask, "recommend"] = False
            df.attrs["freeway_recommend_cleared"] = n_fw_rec

    # 年化 EB／PSI／Δ（向量化；PSI 改為 EB_annual−μ，另保留 psi_legacy）
    phi_cap = float(capture.get("phi_train_only") or 0.5)
    df = attach_hsm_annual_fields(df, phi=phi_cap)
    # 前10% 旗標改對齊 r_hsm（與年化排序一致；舊旗標多由混期 r 產生）
    if "r_hsm" in df.columns and len(df):
        n10_flag = max(1, int(np.ceil(0.10 * len(df))))
        top_hsm = set(df["r_hsm"].fillna(0).nlargest(n10_flag).index)
        old_flag = (
            set(df.index[df["in_model_top10"].fillna(False).astype(bool)])
            if "in_model_top10" in df.columns
            else set()
        )
        df["in_model_top10_legacy"] = (
            df["in_model_top10"].fillna(False).astype(bool)
            if "in_model_top10" in df.columns
            else False
        )
        df["in_model_top10"] = df.index.isin(top_hsm)
        df.attrs["in_model_top10_jaccard_vs_legacy"] = round(
            len(top_hsm & old_flag) / max(len(top_hsm | old_flag), 1), 4
        )
        df.attrs["in_model_top10_n"] = int(len(top_hsm))
        # 排名：1＝最高風險（依 r_hsm）
        df["rank_model_hsm"] = (
            df["r_hsm"].fillna(0).rank(ascending=False, method="min").astype(int)
        )

    return {
        "df": df,
        "n_orphan": n_orphan,
        "capture": capture,
        "missed": missed,
        "budgets": budgets,
        "versions": versions,
        "snap": snap,
        "sensitivity": sensitivity,
    }


def clear_bundle_cache() -> None:
    load_bundle.cache_clear()
    transfer_cal_ab.cache_clear()
    live_eval_pack.cache_clear()


_PALETTE_112 = ("#edf8e9", "#bae4b3", "#74c476", "#31a354", "#006d2c")
_PALETTE_113 = ("#f1eef6", "#bdc9e1", "#74a9cf", "#2b8cbe", "#045a8d")
_PALETTE_114 = ("#f7f4f9", "#c994c7", "#df65b0", "#dd1c77", "#980043")
_PALETTE_MODEL = ("#fdd0a2", "#fd8d3c", "#f16913", "#d94801", "#7f2704")


# 上色時同一欄會被上千個點重複使用，只記住最近一欄的 (欄, 分位數)
_last_breaks: tuple[pd.Series, tuple[float, ...] | None] | None = None


def _color_breaks(q: pd.Series) -> tuple[float, ...] | None:
    """整欄的 50/75/90/95 分位數；整欄都是 0 時回傳 None。"""
    global _last_breaks
    last = _last_breaks
    if last is not None and last[0] is q:
        return last[1]
    qs = None if float(q.max()) <= 0 else tuple(float(q.quantile(b)) for b in (0.50, 0.75, 0.90, 0.95))
    _last_breaks = (q, qs)
    return qs


def _quantile_color(val: float, q: pd.Series, palette: tuple[str, ...]) -> str:
    if val <= 0 or q is None or len(q) == 0:
        return "#cccccc"
    qs = _color_breaks(q)
    if qs is None:
        return "#cccccc"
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
    if str(layer).startswith("112"):
        return _quantile_color(r_val, q, _PALETTE_112)
    if str(layer).startswith("113"):
        return _quantile_color(r_val, q, _PALETTE_113)
    if str(layer).startswith("114"):
        return _quantile_color(r_val, q, _PALETTE_114)
    if sid == missed_id:
        return "#d62728"
    if row.get("in_model_top10") and not row.get("in_hot_top10"):
        return "#ff7f0e"
    return _quantile_color(r_val, q, _PALETTE_MODEL)


def row_to_public(row: pd.Series) -> dict:
    reasons = row.get("reasons")
    if hasattr(reasons, "tolist"):
        reasons = reasons.tolist()
    fx = row_formulas(row)
    eb_map = fx["eb"]  # 混期儲存（地圖排序）
    eb_hsm = fx["eb_hsm_annual"]
    mu_nb = fx["mu_nb"]
    psi = fx["psi"]  # 年化
    features = []
    if float(row.get("pct_motorcycle") or 0) >= 0.25:
        features.append(f"機車相關占比較高（約 {float(row.get('pct_motorcycle') or 0):.0%}）")
    if float(row.get("pct_pedestrian") or 0) >= 0.15:
        features.append(f"行人相關占比較高（約 {float(row.get('pct_pedestrian') or 0):.0%}）")
    if float(row.get("pct_night") or 0) >= 0.25:
        features.append(f"夜間事故占比偏高（約 {float(row.get('pct_night') or 0):.0%}）")
    if float(row.get("pct_no_signal") or 0) >= 0.4:
        features.append(f"較多無號誌情境（約 {float(row.get('pct_no_signal') or 0):.0%}）")
    if int(row.get("near_school") or 0) == 1:
        features.append("靠近學校（約 150 公尺內）")
    if row.get("road_class"):
        features.append(f"道路類型：{row.get('road_class')}")
    if not features:
        features.append("尚無特別突出的單一型態，建議搭配現場勘查。")
    imp = improve_text(row)
    out = {
        "segment_id": row.get("segment_id"),
        "name": place_label(row),
        "unit_type": str(row.get("unit_type") or ""),
        "road_class": str(row.get("road_class") or ""),
        "lat": float(row["lat"]) if pd.notna(row.get("lat")) else None,
        "lon": float(row["lon"]) if pd.notna(row.get("lon")) else None,
        "coords": line_latlon(row["wkt"]) if isinstance(row.get("wkt"), str) else [],
        "y_112": int(row.get("y_112") or 0),
        "y_113": int(row.get("y_113") or 0),
        # 版面①公開卡不帶答案年 y_114（回測請用版面② API）
        "y_train": int(row.get("y_train") or 0),
        "train_label": train_label_of(row),
        "train_counts": train_counts_of(row),
        "rank_unit": "每處" if is_v2(row) else "單位長度",
        "eb": eb_map,
        "eb_hsm_annual": eb_hsm,
        "eb_transfer_cal": fx.get("eb_transfer_cal"),
        "r": fx["r"],
        "r_hsm": fx["r_hsm"],
        "mu_nb": mu_nb,
        "psi": psi,
        "mu_after": fx["mu_after"],
        "pct_above_city": round(_f(row.get("pct_above_city")), 1),
        "pct_pedestrian": float(row.get("pct_pedestrian") or 0),
        "pct_motorcycle": float(row.get("pct_motorcycle") or 0),
        "pct_night": float(row.get("pct_night") or 0),
        "pct_no_signal": float(row.get("pct_no_signal") or 0),
        "near_school": int(row.get("near_school") or 0),
        "in_model_top10": bool(row.get("in_model_top10")),
        "in_hot_top10": bool(row.get("in_hot_top10")),
        "rank_model_hsm": int(row.get("rank_model_hsm") or 0) or None,
        "sample_insufficient": int(row.get("sample_insufficient") or 0),
        "recommend": bool(row.get("recommend")),
        "treatment": str(row.get("treatment") or ""),
        "treatment_short": str(row.get("treatment_short") or ""),
        "action_plan": str(row.get("action_plan") or ""),
        "cost_level": str(row.get("cost_level") or "—"),
        "cost": int(row.get("cost") or 0),
        "delta": fx["delta"],
        "delta_transfer_cal": fx.get("delta_transfer_cal"),
        "cmf": fx["cmf"],
        "p_applicable": fx["p_applicable"],
        "length_m": fx["length_m"],
        "reasons_text": format_reasons(reasons, row),
        "reasons": reasons if isinstance(reasons, list) else [],
        "crash_causes": crash_event_causes(row),
        "crash_form": crash_form_breakdown(row),
        "site_features": features,
        "improve": imp,
        "formula": fx,
        "cmf_disclaimer": str(row.get("cmf_disclaimer") or ""),
        "popup_html": (
            f"<b>{place_label(row)}</b><br>"
            f"訓練期 {train_label_of(row)}：{train_counts_of(row)}<br>"
            f"EB年化={eb_hsm:.4f}｜PSI={psi:.4f}｜r_hsm={fx['r_hsm']:.6f}<br>"
            f"原因：{format_reasons(reasons, row)}<br>"
            f"建議方案：{imp.get('short') or '—'}"
        ),
    }
    return out


def line_latlon(wkt_str: str, max_pts: int = 24) -> list[list[float]]:
    """WKT → [[lat, lon], ...]；只對路段折線回多點（路口面只回中心，避免外環蓋住點擊）。"""
    if not isinstance(wkt_str, str) or not wkt_str.strip():
        return []
    try:
        geom = wkt.loads(wkt_str)
    except Exception:
        return []
    coords: list[list[float]] = []
    if geom.geom_type == "LineString":
        coords = [[float(y), float(x)] for x, y in geom.coords]
    elif geom.geom_type == "MultiLineString":
        for part in geom.geoms:
            coords.extend([[float(y), float(x)] for x, y in part.coords])
    elif geom.geom_type in ("Polygon", "MultiPolygon", "Point"):
        c = geom.centroid
        return [[float(c.y), float(c.x)]]
    if not coords:
        return []
    if len(coords) <= max_pts:
        return coords
    step = max(1, (len(coords) - 1) // max(1, max_pts - 1))
    out = coords[::step]
    if out[-1] != coords[-1]:
        out.append(coords[-1])
    return out


def map_points(
    layer: str,
    *,
    ped=False,
    moto=False,
    night=False,
    school=False,
    ix=False,
    seg=False,
    limit=400,
    as_dict: bool = False,
):
    df = load_bundle()["df"]
    missed_id = load_bundle()["missed"].get("segment_id")
    n_drop = 0

    use_r_hsm = ("年化" in str(layer)) or ("r_hsm" in str(layer).lower())
    if layer.startswith("112") and "y_112" in df.columns:
        base = df[df["y_112"].fillna(0) > 0]
        show = base.nlargest(min(limit, len(base)), "y_112")
        value_col = "y_112"
    elif layer.startswith("113") and "y_113" in df.columns:
        base = df[df["y_113"].fillna(0) > 0]
        show = base.nlargest(min(limit, len(base)), "y_113")
        value_col = "y_113"
    elif layer.startswith("114") and "y_114" in df.columns:
        base = df[df["y_114"].fillna(0) > 0]
        show = base.nlargest(min(limit, len(base)), "y_114")
        value_col = "y_114"
    else:
        flags = (
            df["in_model_top10"].fillna(False)
            | df["in_hot_top10"].fillna(False)
            | (df["segment_id"] == missed_id)
        )
        show = df[flags].copy()
        if "sample_insufficient" in show.columns:
            ok_sample = show["sample_insufficient"].fillna(0).astype(int) == 0
            keep_missed = show["segment_id"] == missed_id
            n_drop = int((~ok_sample & ~keep_missed).sum())
            show = show[ok_sample | keep_missed].copy()
        # 版面①模型圖只用訓練期觀測，不把答案年 114 算進「有觀測」
        if "y_train" in show.columns:
            has_obs = show["y_train"].fillna(0).astype(float) > 0
            keep_missed = show["segment_id"] == missed_id
            n_drop += int((~has_obs & ~keep_missed).sum())
            show = show[has_obs | keep_missed].copy()
        value_col = "r_hsm" if use_r_hsm and "r_hsm" in df.columns else "r"
        sort_col = value_col if value_col in df.columns else "r"
        if len(show) < min(limit, 120):
            extra = df.nlargest(limit, sort_col)
            show = pd.concat([show, extra]).drop_duplicates(subset=["segment_id"]).nlargest(limit, sort_col)
        if show.empty:
            show = df.nlargest(limit, sort_col)

    if ped:
        show = show[show["pct_pedestrian"] >= 0.25]
    if moto:
        show = show[show["pct_motorcycle"] >= 0.25]
    if night:
        show = show[show["pct_night"] >= 0.25]
    if school and "near_school" in show.columns:
        show = show[show["near_school"].fillna(0).astype(int) == 1]
    if ix and "unit_type" in show.columns:
        show = show[show["unit_type"] == "intersection"]
    if seg and "unit_type" in show.columns:
        show = show[show["unit_type"] == "segment"]

    show = show.dropna(subset=["lat", "lon"])
    if len(show) > limit:
        show = show.nlargest(limit, value_col)
    if missed_id and missed_id not in set(show["segment_id"]) and missed_id in set(df["segment_id"]):
        show = pd.concat([show, df[df["segment_id"] == missed_id]], ignore_index=True)

    # 分位用畫面上的點，避免 top-N 全落全區 p95→整圖同一深色
    show_q = show[value_col].fillna(0).astype(float) if value_col in show.columns else None
    if show_q is not None and len(show_q) >= 8 and float(show_q.max()) > 0:
        q = show_q
    else:
        q = df[value_col].fillna(0).astype(float) if value_col in df.columns else df["r"].fillna(0)
    vmax = max(float(q.quantile(0.95)), 1e-6)
    is_year = str(layer).startswith(("112", "113", "114"))
    formula_note = (
        "真實件數圖層（非模型排序）"
        if is_year
        else "地圖色階／排序：每處每年期望件數 EB｜預算Δ：EB·p·(1−CMF)"
        if is_v2(df)
        else "地圖色階／排序：legacy EB、r＝EB/L｜預算Δ：HSM 年化 EB·p·(1−CMF)"
    )
    pts = []
    # 地圖列表精簡：少算公式／少傳 improve／少折線點，前端 popup 自行組
    for _, row in show.iterrows():
        val = float(row.get(value_col) or 0)
        coords = line_latlon(row["wkt"], max_pts=12) if isinstance(row.get("wkt"), str) else []
        ut = str(row.get("unit_type") or "")
        sid = row["segment_id"]
        in_model = bool(row.get("in_model_top10"))
        in_hot = bool(row.get("in_hot_top10"))
        col = risk_color(val, q, missed_id, sid, layer, row)
        eb_hsm = float(row.get("eb_hsm_annual") or 0)
        r_hsm = float(row.get("r_hsm") or 0)
        rank_hsm = int(row.get("rank_model_hsm") or 0) or None
        name = place_label(row)
        reasons = format_reasons(row.get("reasons"))
        # 地圖列表只用欄位短字，避免 improve_text→row_formulas 拖慢整圖
        treat = str(row.get("treatment") or "")
        improve_short = (
            str(row.get("treatment_short") or "").strip()
            or (treat.split("｜")[0].strip() if treat else "")
        )
        pts.append(
            {
                "segment_id": sid,
                "name": name,
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
                "value": val,
                "value_col": value_col,
                "intensity": min(1.0, val / vmax),
                "unit_type": ut,
                "coords": coords,
                "is_missed": sid == missed_id,
                "in_model_top10": in_model,
                "in_hot_top10": in_hot,
                "rank_model_hsm": rank_hsm,
                "color": col,
                "train_counts": train_counts_of(row),
                "y_112": int(row.get("y_112") or 0),
                "y_113": int(row.get("y_113") or 0),
                "y_114": int(row.get("y_114") or 0),
                "r": float(row.get("r") or 0),
                "r_hsm": r_hsm,
                "eb": float(row.get("eb") or 0),
                "eb_hsm_annual": eb_hsm,
                "reasons_text": reasons,
                "improve_short": improve_short,
            }
        )
    meta = {
        "excluded_n": n_drop,
        "sum_y112": int(df["y_112"].fillna(0).sum()) if "y_112" in df.columns else None,
        "sum_y113": int(df["y_113"].fillna(0).sum()) if "y_113" in df.columns else None,
        "sum_y114": int(df["y_114"].fillna(0).sum()) if "y_114" in df.columns else None,
        "value_col": value_col,
        "sort_mode": "r_hsm" if value_col == "r_hsm" or (is_v2(df) and value_col == "r") else ("legacy_r" if value_col == "r" else value_col),
        "formula_note": (
            "本層色階＝r_hsm（HSM 年化）；預算 Δ 同一套年化。"
            if value_col == "r_hsm" and not is_v2(df)
            else formula_note
            if is_v2(df)
            else (
                "地圖色階用 legacy EB／r；預算打包用 HSM 年化 Δ＝EB·p·(1−CMF)。兩套並存非矛盾。"
                if value_col == "r"
                else formula_note
            )
        ),
    }
    if as_dict:
        return {"points": pts, "meta": meta}
    return pts


BUDGET_MIN_WAN = 100
BUDGET_MAX_WAN = 10_000  # 1 億 = 10,000 萬


def _pack_budget(df: pd.DataFrame, budget: int, *, sort_col: str) -> tuple[list[dict], float, float, set, list[dict]]:
    """依成本貪婪打包；cost／budget 單位皆為「萬」。

    回傳：chosen, total_delta, total_sev, used_ids, deferred（因預算跳過的候選）
    delta／效益比一律用年化 HSM（EB·p·(1−CMF)），不用混期儲存 Δ。
    """
    if "cost" not in df.columns:
        return [], 0.0, 0.0, set(), []
    if "recommend" not in df.columns:
        return [], 0.0, 0.0, set(), []
    pool = df[
        (df["cost"].fillna(0).astype(float) > 0)
        & (df["recommend"].fillna(False).astype(bool))
    ].copy()
    # 雙重保險：高快速／聯外永不進預算打包（即使上游 recommend 殘留）
    if "road_class" in pool.columns:
        pool = pool[pool["road_class"].astype(str) != "快速／聯外"]
    if pool.empty:
        return [], 0.0, 0.0, set(), []
    if "delta_hsm" not in pool.columns:
        pool = attach_hsm_annual_fields(pool, phi=train_phi())
    pool["delta"] = pool["delta_hsm"].fillna(0).astype(float)
    if "delta_severity_hsm" in pool.columns:
        pool["delta_severity"] = pool["delta_severity_hsm"].fillna(0).astype(float)
    elif "delta_severity" in pool.columns:
        pool["delta_severity"] = pool["delta_severity"].fillna(0).astype(float) / train_years_of(pool)
    pool = pool[pool["delta"].astype(float) > 0]
    if pool.empty:
        return [], 0.0, 0.0, set(), []
    pool["benefit_per_cost"] = pool["delta"].astype(float) / pool["cost"].astype(float).clip(lower=1)
    if sort_col not in pool.columns:
        if sort_col == "hot_score" and "y_113" in pool.columns:
            pool["hot_score"] = pool["y_113"].fillna(0).astype(float)
        elif sort_col == "benefit_per_cost":
            pass
        else:
            sort_col = "delta"
    pool = pool.sort_values(sort_col, ascending=False)
    chosen: list[dict] = []
    deferred: list[dict] = []
    spent = 0
    total_delta = 0.0
    total_sev = 0.0
    used: set = set()
    rank = 0
    for r in pool.to_dict("records"):  # 比 iterrows 快很多，大縣市才不會卡住
        sid = r["segment_id"]
        if sid in used:
            continue
        cost = int(r["cost"])
        delta = float(r.get("delta") or 0)
        bpc = float(r.get("benefit_per_cost") or (delta / max(cost, 1)))
        place = place_label(r)
        reasons = format_reasons(r.get("reasons"))
        r_val = float(r.get("r") or 0)
        psi_val = float(r.get("psi") or 0)
        if pd.isna(r.get("psi")):
            psi_val = float(r.get("eb") or 0) - float(r.get("mu_nb") or 0)
        treat = str(r.get("treatment_short") or r.get("treatment") or "")
        if spent + cost > budget:
            remain = max(0, budget - spent)
            deferred.append(
                {
                    "segment_id": sid,
                    "name": place,
                    "r": round(r_val, 6),
                    "eb": round(float(r.get("eb") or 0), 4),
                    "delta": round(delta, 4),
                    "cost": cost,
                    "cost_level": str(r.get("cost_level") or "—"),
                    "benefit_per_cost": round(bpc, 6),
                    "treatment": treat,
                    "recommend": True,
                    "why_deferred": (
                        f"暫緩：本預算剩餘 {remain} 萬，不足以支付此案成本 {cost} 萬；"
                        f"效益／成本比約 {bpc:.4f}（預期少 {delta:.2f} 件），"
                        f"已優先納入更高 Δ／成本的據點。風險 r={r_val:.4f}｜PSI={psi_val:.2f}。"
                        f"主因：{reasons}。建議下一期預算或調高額度後再辦。"
                    ),
                }
            )
            continue
        rank += 1
        why = (
            f"優先納入（第 {rank} 順位）：效益／成本比約 {bpc:.4f}（預期少 {delta:.2f} 件／成本 {cost} 萬"
            f"，約每萬元少 {bpc:.4f} 件），在可推薦案中屬高報酬。"
            f"風險 r={r_val:.4f}｜超額 PSI={psi_val:.2f}｜訓練期 {int(r.get('y_train') or 0)} 件。"
            f"對應主因「{reasons}」，採「{treat or '對應工法'}」可對準型態；"
            f"納入後累計已用 {spent + cost}/{budget} 萬。"
        )
        chosen.append(
            {
                "segment_id": sid,
                "name": place,
                "treatment": treat,
                "action_plan": str(r.get("action_plan") or ""),
                "delta": round(delta, 4),
                "delta_severity": round(float(r.get("delta_severity") or 0), 4),
                "cost": cost,
                "cost_level": str(r.get("cost_level") or "—"),
                "benefit_per_cost": round(bpc, 6),
                "priority_rank": rank,
                "why_selected": why,
                "r": round(r_val, 6),
                "psi": round(psi_val, 4),
                "needs_field_survey": True,
            }
        )
        spent += cost
        total_delta += delta
        total_sev += float(r.get("delta_severity") or 0)
        used.add(sid)
    return chosen, total_delta, total_sev, used, deferred


def build_budget(tier: int) -> dict:
    """動態預算檔：100 萬～1 億（10,000 萬）。"""
    tier = int(tier)
    if tier < BUDGET_MIN_WAN or tier > BUDGET_MAX_WAN:
        raise ValueError(f"budget tier must be {BUDGET_MIN_WAN}–{BUDGET_MAX_WAN} 萬")
    df = load_bundle()["df"]
    chosen, d_m, d_sev, used, deferred = _pack_budget(df, tier, sort_col="benefit_per_cost")
    _, d_h, _, _, _ = _pack_budget(df, tier, sort_col="hot_score")
    spent = int(sum(it["cost"] for it in chosen))
    remain = max(0, tier - spent)

    # 預算不足暫緩：先列打包時跳過的高效益案，再補高風險未納入
    not_sel: list[dict] = []
    seen = set(used)
    for it in deferred:
        if it["segment_id"] in seen:
            continue
        not_sel.append(it)
        seen.add(it["segment_id"])
        if len(not_sel) >= 15:
            break
    if len(not_sel) < 15:
        leftover = df[
            (~df["segment_id"].isin(seen))
            & (df["in_model_top10"].fillna(False) | (df["r"] >= df["r"].quantile(0.95)))
            & (df["sample_insufficient"].fillna(0).astype(int) == 0)
        ].nlargest(20, "r")
        for _, r in leftover.iterrows():
            sid = r["segment_id"]
            if sid in seen:
                continue
            cost = int(r.get("cost") or 0)
            delta = float(r.get("delta") or 0)
            bpc = delta / max(cost, 1) if cost > 0 else 0.0
            reasons = format_reasons(r.get("reasons"))
            r_val = float(r.get("r") or 0)
            psi_val = float(r.get("psi") or 0)
            if "psi" not in r.index or (isinstance(r.get("psi"), float) and pd.isna(r.get("psi"))):
                psi_val = float(r.get("eb") or 0) - float(r.get("mu_nb") or 0)
            rec = bool(r.get("recommend"))
            if not rec:
                why = (
                    f"暫緩：風險偏高（r={r_val:.4f}）但未達工法推薦條件或樣本／型態不符，"
                    f"本預算不排施工；建議先現場勘查。主因：{reasons}。"
                )
            elif cost > 0 and spent + cost > tier:
                why = (
                    f"暫緩：成本 {cost} 萬，本預算剩餘 {remain} 萬不足；"
                    f"效益／成本比約 {bpc:.4f}（預期少 {delta:.2f} 件）低於或晚於已納入案。"
                    f"風險 r={r_val:.4f}｜PSI={psi_val:.2f}。主因：{reasons}。"
                )
            else:
                why = (
                    f"暫緩：同預算下效益／成本比（約 {bpc:.4f}）低於已納入案，"
                    f"故先處理預期減件／成本更划算的據點；本案仍屬高風險（r={r_val:.4f}）。"
                    f"主因：{reasons}。可列入下一期或加碼預算。"
                )
            not_sel.append(
                {
                    "segment_id": sid,
                    "name": place_label(r),
                    "r": round(r_val, 6),
                    "eb": round(float(r.get("eb") or 0), 4),
                    "delta": round(delta, 4),
                    "cost": cost,
                    "cost_level": str(r.get("cost_level") or "—"),
                    "benefit_per_cost": round(bpc, 6),
                    "treatment": str(r.get("treatment_short") or r.get("treatment") or ""),
                    "recommend": rec,
                    "why_deferred": why,
                }
            )
            seen.add(sid)
            if len(not_sel) >= 15:
                break

    return {
        "tier": tier,
        "items": chosen,
        "n_shown": len(chosen),
        "n": len(chosen),
        "spent": spent,
        "budget": tier,
        "remain": remain,
        "delta_model": round(d_m, 2),
        "delta_severity_model": round(d_sev, 2),
        "delta_hotspot_same_budget": round(d_h, 2),
        "delta_scale": "hsm_annual",
        "not_selected_high_risk": not_sel,
        "selection_rule": (
            "納入規則：在可推薦案中依「預期少件／成本」（效益成本比）貪婪打包，"
            "使同預算下模擬減件最大化；非只看事故件數熱點。"
            "Δ 為年化 HSM·p·(1−CMF)，非混期儲存值。"
        ),
        "disclaimer": "依國外 CMF 模擬預期約可減少之件數／嚴重度，尚未以臺南施工前後資料校正。",
        "note": (
            f"預算區間 {BUDGET_MIN_WAN} 萬～1 億；成本為假設相對等級示意金額。"
            f"已用 {spent}/{tier} 萬（餘 {remain} 萬）。Δ 尺度＝年化 HSM。"
        ),
    }


def missed_public() -> dict:
    """漏網主案例完整說明，給側欄／詳情用。"""
    b = load_bundle()
    m = b["missed"]
    sid = m.get("segment_id")
    df = b["df"]
    card = None
    if sid and sid in set(df["segment_id"]):
        card = row_to_public(df[df["segment_id"] == sid].iloc[0])
    cases = []
    for c in (m.get("cases") or [])[:5]:
        sid_c = c.get("segment_id")
        y112 = int(c.get("y_112") or 0)
        y113 = int(c.get("y_113") or 0)
        rr = None
        if sid_c and sid_c in set(df["segment_id"]):
            rr = df[df["segment_id"] == sid_c].iloc[0]
            y112 = int(rr.get("y_112") or y112)
            y113 = int(rr.get("y_113") or y113)
        cases.append(
            {
                "segment_id": sid_c,
                "place": place_label(c if rr is None else rr),
                "y_112": y112,
                "y_113": y113,
                "y_train": int(rr.get("y_train") or 0) if rr is not None else y112 + y113,
                "eb": round(float(c.get("eb") or 0), 2),
                "pct_motorcycle": round(float(c.get("pct_motorcycle") or 0) * 100, 1),
                "pct_no_signal": round(float(c.get("pct_no_signal") or 0) * 100, 1),
                "rank_model": c.get("rank_model"),
                "rank_hot": c.get("rank_hot"),
            }
        )
    place = (card or {}).get("name") or place_label(m)
    common = m.get("common_features") or {}
    y_train = int((card or {}).get("y_train") or 0) or (
        int((card or {}).get("y_112") or 0) + int((card or {}).get("y_113") or m.get("y_113") or 0)
    )
    if m.get("story"):
        story = str(m["story"])
    else:
        story = (
            f"「{place}」是漏網主案例：113 熱點未進前 10%，模型有納入；"
            f"訓練期 {train_label_of(df)} 合計約 {y_train} 件"
            f"（逐年 {(card or {}).get('train_counts') or '—'}）。"
            f"型態偏機車相關約 {float(m.get('pct_motorcycle') or 0):.0%}。"
            f"答案年回測請看版面②。"
        )
    return {
        "segment_id": sid,
        "place": place,
        "name": m.get("name"),
        "unit_type": m.get("unit_type"),
        "y_112": int((card or {}).get("y_112") or 0),
        "y_113": int((card or {}).get("y_113") or m.get("y_113") or 0),
        "y_train": y_train,
        "eb": round(float(m.get("eb") or 0), 2),
        "rank_model": m.get("rank_model"),
        "rank_hot": m.get("rank_hot"),
        "pct_motorcycle": round(float(m.get("pct_motorcycle") or 0) * 100, 1),
        "pct_no_signal": round(float(m.get("pct_no_signal") or 0) * 100, 1),
        "pct_night": round(float(m.get("pct_night") or 0) * 100, 1),
        "near_school": int(m.get("near_school") or 0),
        "mode": m.get("mode"),
        "n": m.get("n"),
        "train_label": train_label_of(df),
        "train_counts": (card or {}).get("train_counts"),
        "rule": f"本頁只用 {train_label_of(df)} 排序與解讀；答案年回測見版面②。",
        "story": story,
        "cases": cases,
        "common_features": common,
        "card": card,
        "lat": (card or {}).get("lat"),
        "lon": (card or {}).get("lon"),
    }


def cong_label(j: float) -> str:
    if j < 0.33:
        return "順暢"
    if j < 0.66:
        return "緩行"
    return "壅塞"


def cmf_effect_verdict(
    *,
    eb_before: float,
    eb_after: float,
    cong_before: float | None = None,
    cong_after: float | None = None,
) -> dict:
    """施工後 CMF 模擬是否「有效」的說明（示意，非實測保證）。"""
    eb0 = float(eb_before or 0)
    eb1 = float(eb_after or 0)
    delta = eb0 - eb1
    pct = (delta / eb0 * 100.0) if eb0 > 1e-9 else 0.0
    cong0 = None if cong_before is None else float(cong_before)
    cong1 = None if cong_after is None else float(cong_after)
    cong_drop = (cong0 - cong1) if (cong0 is not None and cong1 is not None) else 0.0
    cong_txt = ""
    if cong0 is not None and cong1 is not None:
        cong_txt = (
            f"；塞車 {cong_label(cong0)}→{cong_label(cong1)}"
            f"（指數 {cong0:.2f}→{cong1:.2f}，降 {cong_drop:.2f}）"
        )
    # 門檻：EB 少 ≥8% 且有正減件 → 有效；有減件但 <8% → 有限；否則不明顯
    if delta >= 0.15 and pct >= 8.0:
        level = "effective"
        label = "有效"
        chip = "green"
        why = (
            f"施工後模擬有效：預期 EB {eb0:.2f}→{eb1:.2f}（約少 {delta:.2f} 件，−{pct:.0f}%）"
            f"{cong_txt}。依國外 CMF 示意，僅排序參考、非實測保證。"
        )
    elif delta > 0.02 or cong_drop > 0.03:
        level = "limited"
        label = "有限有效"
        chip = ""
        why = (
            f"施工後模擬有限有效：EB {eb0:.2f}→{eb1:.2f}（約少 {delta:.2f} 件，−{pct:.0f}%）"
            f"{cong_txt}。效益偏小，宜搭配現場勘查再定案。"
        )
    else:
        level = "weak"
        label = "效果不明顯"
        chip = ""
        why = (
            f"施工後模擬效果不明顯：EB {eb0:.2f}→{eb1:.2f}（約少 {delta:.2f} 件）"
            f"{cong_txt}。建議重選工法或先現場確認條件。"
        )
    return {
        "effect_level": level,
        "effect_label": label,
        "effect_chip": chip,
        "effect_why": why,
        "delta_eb": round(delta, 4),
        "delta_eb_pct": round(pct, 2),
        "cong_drop": round(float(cong_drop or 0), 4),
    }


def _fix_place_in_plan(text: str, place: str) -> str:
    s = str(text or "")
    if not s:
        return ""
    return (
        s.replace("「該交叉路口」", f"「{place}」")
        .replace("該交叉路口", place)
        .replace("「該路段」", f"「{place}」")
        .replace("該路段", place)
    )


# 假車流情境（示意倍率，非實測）
FLOW_TIME_OPTIONS = {
    "peak_am": {"label": "尖峰上班（07–09）", "q": 1.35, "cong": 1.22},
    "day": {"label": "日間平峰（10–15）", "q": 1.00, "cong": 1.00},
    "peak_pm": {"label": "尖峰下班（17–19）", "q": 1.40, "cong": 1.28},
    "night": {"label": "夜間（22–05）", "q": 0.48, "cong": 0.88},
    "weekend": {"label": "週末午後", "q": 1.18, "cong": 1.12},
}
FLOW_WEATHER_OPTIONS = {
    "clear": {"label": "晴", "q": 1.00, "cong": 1.00},
    "cloudy": {"label": "陰", "q": 0.97, "cong": 1.05},
    "rain_light": {"label": "小雨", "q": 0.90, "cong": 1.22},
    "rain_heavy": {"label": "大雨", "q": 0.72, "cong": 1.45},
}


def flow_scenario_meta(time_slot: str = "day", weather: str = "clear") -> dict:
    t = FLOW_TIME_OPTIONS.get(time_slot) or FLOW_TIME_OPTIONS["day"]
    w = FLOW_WEATHER_OPTIONS.get(weather) or FLOW_WEATHER_OPTIONS["clear"]
    return {
        "time_slot": time_slot if time_slot in FLOW_TIME_OPTIONS else "day",
        "weather": weather if weather in FLOW_WEATHER_OPTIONS else "clear",
        "time_label": t["label"],
        "weather_label": w["label"],
        "q_factor": round(float(t["q"]) * float(w["q"]), 4),
        "cong_factor": round(float(t["cong"]) * float(w["cong"]), 4),
        "time_options": [{"id": k, "label": v["label"]} for k, v in FLOW_TIME_OPTIONS.items()],
        "weather_options": [{"id": k, "label": v["label"]} for k, v in FLOW_WEATHER_OPTIONS.items()],
        "note": "時段／天氣僅調整假車流示意倍率，非實測路況。",
    }


def apply_flow_scenario(
    sim: pd.DataFrame,
    *,
    time_slot: str = "day",
    weather: str = "clear",
) -> pd.DataFrame:
    """依時段／天氣調整假流量與塞車指數（施工前為主；施工後同步套用以便對照）。"""
    out = sim.copy()
    meta = flow_scenario_meta(time_slot, weather)
    qf = float(meta["q_factor"])
    cf = float(meta["cong_factor"])
    for col_q, col_c in (("q_before", "cong_before"), ("q_after", "cong_after")):
        if col_q in out.columns:
            out[col_q] = out[col_q].astype(float) * qf
            # 正規化回 0–1 近似，避免倍率把相對關係沖掉太多
            qq = out[col_q]
            out[col_q] = ((qq - qq.min()) / max(float(qq.max() - qq.min()), 1e-9)).clip(0, 1)
        if col_c in out.columns:
            jam = out[col_c].astype(float) * cf
            # 夜間：夜間事故占比較高路段略增塞車（視認差）
            if meta["time_slot"] == "night" and "pct_night" in out.columns:
                night_boost = 1.0 + 0.18 * out["pct_night"].fillna(0).astype(float).clip(0, 1)
                jam = jam * night_boost
            # 雨天：視距不良略增
            if meta["weather"] in {"rain_light", "rain_heavy"} and "pct_poor_sight" in out.columns:
                sight_boost = 1.0 + 0.12 * out["pct_poor_sight"].fillna(0).astype(float).clip(0, 1)
                jam = jam * sight_boost
            out[col_c] = jam.clip(0, 1)
    out.attrs["flow_scenario"] = meta
    return out


def fake_flow(df: pd.DataFrame) -> pd.Series:
    r = df["r"].fillna(0).astype(float).clip(lower=0)
    L = np.sqrt(df["length_m"].fillna(1).astype(float).clip(lower=1))
    q = (1.0 + r) * L
    return (q - q.min()) / max(float(q.max() - q.min()), 1e-9)


def fake_congestion(df: pd.DataFrame, q: pd.Series | None = None) -> pd.Series:
    speed = df["speed_median"] if "speed_median" in df.columns else pd.Series(40.0, index=df.index)
    speed = speed.fillna(40).astype(float).clip(8, 90)
    r = df["r"].fillna(0).astype(float).clip(lower=0)
    if q is None:
        q = fake_flow(df)
    r95 = float(r.quantile(0.95)) if len(r) else 1.0
    r_n = (r / max(r95, 1e-9)).clip(0, 1)
    slow = 1.0 - (speed - 8) / 82.0
    jam = 0.40 * slow + 0.35 * q.astype(float) + 0.25 * r_n
    return jam.clip(0, 1)


def apply_cmf_after(df: pd.DataFrame, selected: set[str]) -> pd.DataFrame:
    """施工前後假車流／塞車（CMF 模擬，非實測）。"""
    out = df.copy()
    out["eb_after"] = out["eb"].astype(float)
    out["delta_sim"] = 0.0
    out["changed"] = False
    out["change_note"] = ""
    out["effect_level"] = ""
    out["effect_label"] = ""
    out["effect_why"] = ""
    if "cost" not in out.columns:
        out["cost"] = 0
    mask = out["segment_id"].isin(selected) & out["recommend"].fillna(False).astype(bool) & (out["cost"].fillna(0) > 0)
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

    # 假車流示意固定用「每公尺」風險；新模型的 r 是每處件數，不能直接代入
    r_before = out["eb"].astype(float) / out["length_m"].clip(lower=1)
    out["r_after"] = out["eb_after"] / out["length_m"].clip(lower=1)
    out["q_before"] = fake_flow(out.assign(r=r_before))
    out["q_after"] = fake_flow(out.assign(r=out["r_after"]))
    out["cong_before"] = fake_congestion(out.assign(r=r_before), out["q_before"])
    cong_a = out["cong_before"].astype(float).copy()
    q_a = out["q_after"].astype(float).copy()

    # 1) 已選＋有工法：大幅紓解（施工後圖要明顯比施工前順）
    for i, row in out[out["changed"]].iterrows():
        eb = max(float(row["eb"]), 0.05)
        relief = 0.28 + 0.52 * min(1.0, float(row["delta_sim"]) / eb)
        cong_a.at[i] = float(row["cong_before"]) * (1.0 - relief)
        q_a.at[i] = float(row["q_after"]) * (1.0 - 0.55 * relief)
        place = place_label(row)
        note = _fix_place_in_plan(str(row["change_note"]), place)
        verdict = cmf_effect_verdict(
            eb_before=float(row["eb"]),
            eb_after=float(row["eb_after"]),
            cong_before=float(row["cong_before"]),
            cong_after=float(cong_a.at[i]),
        )
        out.at[i, "change_note"] = (
            f"{note}；塞車 {cong_label(float(row['cong_before']))}"
            f"→{cong_label(cong_a.at[i])}（指數 {float(row['cong_before']):.2f}→{cong_a.at[i]:.2f}）。"
            f"【施工後判定：{verdict['effect_label']}】{verdict['effect_why']}"
        )
        out.at[i, "effect_level"] = verdict["effect_level"]
        out.at[i, "effect_label"] = verdict["effect_label"]
        out.at[i, "effect_why"] = verdict["effect_why"]

    # 2) 其餘已選建設點：施工區管理效應（即使尚未算到 CMF 也要變順）
    sel_mask = out["segment_id"].isin(selected) & ~out["changed"].astype(bool)
    if sel_mask.any():
        cong_a.loc[sel_mask] = (cong_a.loc[sel_mask] * 0.72).clip(0, 1)
        q_a.loc[sel_mask] = (q_a.loc[sel_mask] * 0.82).clip(lower=0)

    # 3) 鄰近／高壅塞外溢：施工後路網整體略紓解，地圖顏色／流動會明顯不同
    spill = (~out["changed"].astype(bool)) & (cong_a > 0.40)
    if spill.any():
        # 越塞的點紓解越多（最高再降約 22%）
        factor = (1.0 - (0.10 + 0.12 * cong_a.loc[spill].clip(0, 1))).clip(0.75, 0.95)
        cong_a.loc[spill] = (cong_a.loc[spill] * factor).clip(0, 1)
        q_a.loc[spill] = (q_a.loc[spill] * (0.92 + 0.0 * factor)).clip(lower=0)

    # 4) 空間外溢：靠近已改動點的事故點再降一截
    if out["changed"].any() and {"lat", "lon"}.issubset(out.columns):
        ch = out.loc[out["changed"], ["lat", "lon"]].dropna()
        if len(ch):
            clat = ch["lat"].to_numpy(dtype=float)
            clon = ch["lon"].to_numpy(dtype=float)
            lat = out["lat"].to_numpy(dtype=float)
            lon = out["lon"].to_numpy(dtype=float)
            near = np.zeros(len(out), dtype=bool)
            for la, lo in zip(clat, clon):  # 座標缺值時比較結果為 False，自然略過
                near |= (la - lat) ** 2 + (lo - lon) ** 2 < (0.012**2)  # ~1.3 km
            near &= ~out["changed"].to_numpy(dtype=bool)
            cong_a = cong_a.where(~near, cong_a * 0.80)
            q_a = q_a.where(~near, q_a * 0.88)

    out["q_after"] = q_a.clip(lower=0)
    out["cong_after"] = cong_a.clip(0, 1)
    return out


def flow_map_points(
    selected_ids: list[str] | None = None,
    *,
    phase: str = "before",
    limit: int = 420,
    tier: int | str = 1000,
    time_slot: str = "day",
    weather: str = "clear",
) -> dict:
    """假車流地圖點／線（對齊 Streamlit flow_map）。phase=before|after。"""
    b = load_bundle()
    df = b["df"]
    try:
        tier_n = int(tier)
    except Exception:
        tier_n = 1000
    tier_n = max(BUDGET_MIN_WAN, min(BUDGET_MAX_WAN, tier_n))
    default_ids = [x["segment_id"] for x in build_budget(tier_n).get("items", [])]
    if not selected_ids:
        selected_ids = list(default_ids)
    selected = set(selected_ids)
    sim = apply_cmf_after(df, selected)
    sim = apply_flow_scenario(sim, time_slot=time_slot, weather=weather)
    scenario = flow_scenario_meta(time_slot, weather)

    cong_col = "cong_before" if phase == "before" else "cong_after"
    q_col = "q_before" if phase == "before" else "q_after"

    # 只保留有事故的單元（訓練期或答案年）；建設選集一律保留
    crash = sim.copy()
    if "y_train" in crash.columns:
        y_tr = crash["y_train"].fillna(0).astype(float)
    elif "y_112" in crash.columns and "y_113" in crash.columns:
        y_tr = crash["y_112"].fillna(0).astype(float) + crash["y_113"].fillna(0).astype(float)
    else:
        y_tr = pd.Series(0.0, index=crash.index)
    y114 = crash["y_114"].fillna(0).astype(float) if "y_114" in crash.columns else pd.Series(0.0, index=crash.index)
    crash["_crash_n"] = y_tr + y114
    has_crash = crash["_crash_n"] > 0
    in_sel = crash["segment_id"].isin(selected)
    crash = crash[has_crash | in_sel].copy()
    crash = crash[crash["lat"].notna() & crash["lon"].notna()].copy()

    # 控點數：事故多／壅塞高優先，建設選集強制納入
    cap_n = min(max(int(limit), 180), 320)
    if len(crash) > cap_n:
        rank = (
            crash["_crash_n"].astype(float) * 0.55
            + crash[cong_col].fillna(0).astype(float) * 0.45
        )
        crash = crash.assign(_rank=rank)
        keep = set(crash.nlargest(cap_n, "_rank")["segment_id"]) | selected
        crash = crash[crash["segment_id"].isin(keep)].copy()

    # 事故點之間最近鄰連線（點對點，非全路網）
    links: list[dict] = []
    if len(crash) >= 2:
        coords = crash[["segment_id", "lat", "lon", cong_col, q_col]].copy()
        coords["lat"] = coords["lat"].astype(float)
        coords["lon"] = coords["lon"].astype(float)
        lats = coords["lat"].to_numpy()
        lons = coords["lon"].to_numpy()
        sids = coords["segment_id"].astype(str).tolist()
        cong_v = coords[cong_col].fillna(0).astype(float).to_numpy()
        # 經緯度近似距離（度）；約 0.03≈3km 內才連
        max_d2 = (0.028) ** 2
        k_nn = 2
        seen_edge: set[tuple[str, str]] = set()
        for i in range(len(sids)):
            dlat = lats - lats[i]
            dlon = lons - lons[i]
            d2 = dlat * dlat + dlon * dlon
            d2[i] = 1e9
            order = np.argsort(d2)[: k_nn + 2]
            linked = 0
            for j in order:
                if linked >= k_nn:
                    break
                if d2[j] > max_d2:
                    continue
                a, b = sids[i], sids[int(j)]
                edge = (a, b) if a < b else (b, a)
                if edge in seen_edge:
                    continue
                seen_edge.add(edge)
                jam_e = float(0.5 * (cong_v[i] + cong_v[int(j)]))
                if a in selected or b in selected:
                    col = "#2ca02c"
                elif jam_e < 0.33:
                    col = "#74c476"
                elif jam_e < 0.66:
                    col = "#fdae6b"
                else:
                    col = "#e31a1c"
                links.append(
                    {
                        "a": a,
                        "b": b,
                        "coords": [[float(lats[i]), float(lons[i])], [float(lats[j]), float(lons[j])]],
                        "cong": round(jam_e, 3),
                        "color": col,
                        "animate": True,
                        "weight": 2 + int(4 * jam_e) + (2 if (a in selected or b in selected) else 0),
                    }
                )
                linked += 1

    pts = []
    for _, row in crash.iterrows():
        jam = float(row.get(cong_col) or 0)
        sid = row["segment_id"]
        sel = sid in selected
        ut = str(row.get("unit_type") or "")
        if sel:
            color = "#2ca02c"
        elif jam < 0.33:
            color = "#74c476"
        elif jam < 0.66:
            color = "#fdae6b"
        else:
            color = "#e31a1c"
        raw_reasons = row.get("reasons")
        if hasattr(raw_reasons, "tolist"):
            raw_reasons = raw_reasons.tolist()
        if not isinstance(raw_reasons, list):
            raw_reasons = []
        reasons = format_reasons(raw_reasons, row)
        y112 = int(row.get("y_112") or 0)
        y113 = int(row.get("y_113") or 0)
        y_train = int(row.get("y_train") or (y112 + y113))
        y_114 = int(row.get("y_114") or 0)
        pts.append(
            {
                "segment_id": sid,
                "name": place_label(row),
                "lat": float(row["lat"]) if pd.notna(row.get("lat")) else None,
                "lon": float(row["lon"]) if pd.notna(row.get("lon")) else None,
                # 給點選縮放用（畫面上仍以 links 連點為主，不強制畫折線）
                "coords": line_latlon(row["wkt"]) if isinstance(row.get("wkt"), str) else [],
                "cong": round(jam, 3),
                "cong_label": cong_label(jam),
                "q": round(float(row.get(q_col) or 0), 3),
                "selected": sel,
                "changed": bool(row.get("changed")),
                "animate": False,
                "network": False,
                "has_crash": True,
                "weight": 3 + int(3 * jam) + (2 if sel else 0),
                "unit_type": ut,
                "color": color,
                "speed": float(row.get("speed_median") or 0),
                "y_112": y112,
                "y_113": y113,
                "y_train": y_train,
                "y_114": y_114,
                "r": round(float(row.get("r") or 0), 3),
                "reasons": raw_reasons,
                "reasons_text": reasons,
                "eb": round(float(row.get("eb") or 0), 2),
                "eb_after": round(float(row.get("eb_after") or 0), 2),
                "change_note": str(row.get("change_note") or ""),
                "treatment_short": str(row.get("treatment_short") or ""),
                "action_plan": _fix_place_in_plan(str(row.get("action_plan") or ""), place_label(row)),
                "effect_level": str(row.get("effect_level") or ""),
                "effect_label": str(row.get("effect_label") or ""),
                "effect_why": str(row.get("effect_why") or ""),
                "improve": improve_text(row),
            }
        )

    changed = sim[sim["changed"]]
    delta_total = float(changed["delta_sim"].sum()) if len(changed) else 0.0
    eb_before = float(sim.loc[sim["segment_id"].isin(selected), "eb"].sum()) if selected else 0.0
    eb_after = float(sim.loc[sim["segment_id"].isin(selected), "eb_after"].sum()) if selected else 0.0
    cong_drop = float((changed["cong_before"] - changed["cong_after"]).sum()) if len(changed) else 0.0
    summary_rows = []
    for _, row in changed.iterrows():
        place = place_label(row)
        verdict = cmf_effect_verdict(
            eb_before=float(row.get("eb") or 0),
            eb_after=float(row.get("eb_after") or 0),
            cong_before=float(row.get("cong_before") or 0),
            cong_after=float(row.get("cong_after") or 0),
        )
        summary_rows.append(
            {
                "segment_id": str(row.get("segment_id") or ""),
                "place": place,
                "treatment": str(row.get("treatment_short") or row.get("treatment") or ""),
                "plan": _fix_place_in_plan(str(row.get("action_plan") or ""), place)[:160],
                "cong_before": cong_label(float(row["cong_before"])),
                "cong_after": cong_label(float(row["cong_after"])),
                "cong_before_idx": round(float(row["cong_before"]), 3),
                "cong_after_idx": round(float(row["cong_after"]), 3),
                "eb": round(float(row["eb"]), 2),
                "eb_after": round(float(row["eb_after"]), 2),
                "delta_eb": verdict["delta_eb"],
                "delta_eb_pct": verdict["delta_eb_pct"],
                "effect_level": verdict["effect_level"],
                "effect_label": verdict["effect_label"],
                "effect_why": verdict["effect_why"],
                "reasons_text": format_reasons(row.get("reasons"), row),
                "note": str(row.get("change_note") or verdict["effect_why"]),
            }
        )

    pool = df[df["recommend"].fillna(False) | df["in_model_top10"].fillna(False)].copy()
    if pool.empty:
        pool = df.nlargest(120, "r")
    # 確保預算預設建設都在名單內
    if default_ids:
        missing = [sid for sid in default_ids if sid not in set(pool["segment_id"])]
        if missing:
            pool = pd.concat([pool, df[df["segment_id"].isin(missing)]], ignore_index=True)
    places = [
        {
            "segment_id": r["segment_id"],
            "name": place_label(r),
            "in_budget_default": r["segment_id"] in set(default_ids),
            "recommend": bool(r.get("recommend")),
        }
        for _, r in pool.iterrows()
    ]
    places.sort(key=lambda p: (0 if p["in_budget_default"] else 1, str(p["name"] or "")))

    return {
        "phase": phase,
        "tier": str(tier_n),
        "selected": list(selected),
        "default_selected": default_ids,
        "n": len(pts),
        "n_links": len(links),
        "points": pts,
        "links": links,
        "mode": "accident_graph",
        "metrics": {
            "n_selected": len(selected),
            "n_crash_points": len(pts),
            "n_links": len(links),
            "eb_before": round(eb_before, 2),
            "eb_after": round(eb_after, 2),
            "delta_sim": round(delta_total, 2),
            "cong_drop": round(cong_drop, 2),
            "cong_mean_before": round(float(sim["cong_before"].mean()), 3) if len(sim) else 0.0,
            "cong_mean_after": round(float(sim["cong_after"].mean()), 3) if len(sim) else 0.0,
            "time_label": scenario["time_label"],
            "weather_label": scenario["weather_label"],
        },
        "scenario": scenario,
        "changed": summary_rows,
        "places": places,
        "note": (
            f"只標示有事故的點，並以點對點連線＋流動動畫；情境：{scenario['time_label']}｜{scenario['weather_label']}；"
            "施工後＝CMF 模擬，非實測。"
        ),
    }
