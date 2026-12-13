"""縣市行政區新模型：完整路網單元＋跨區環境基準＋EB（與內建永康 notebooks/04 相同做法）。

- 單元：行政區完整路網（路口＋≤100m 路段，雙向道路只算一次），包含沒出過事故的地點。
- 訓練只用 110–113；114 只當答案。事故型態占比也只取訓練年。
- 環境基準 μ 由「其他」行政區的路網與周邊事故學來；再以 EB 融合本地點四年件數。
- 排序 r＝EB＝每處每年期望件數（不除以路長）。
需要 raw/extra/network_features.parquet（scripts/model_select.py 產生）。
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

TRAIN = ["110", "111", "112", "113"]
LABEL = "114"
NET_FILE = ROOT / "raw" / "extra" / "network_features.parquet"
CASE_DIR = ROOT / "raw" / "extra" / "cases"
FLAG_COLS = {
    "pct_motorcycle": "pct_motorcycle", "pct_pedestrian": "pct_pedestrian", "pct_car": "pct_car",
    "pct_sideswipe": "is_sideswipe", "pct_rear_end": "is_rear_end", "pct_angle": "is_angle", "pct_other_crash": "is_other_crash",
    "pct_no_signal": "no_signal", "pct_intersection": "is_intersection", "pct_night": "is_night",
    "pct_rain": "is_rain", "pct_poor_sight": "poor_sight",
}
KEYS = ["發生日期", "發生時間", "事故類別名稱", "經度", "緯度"]


# ---------------------------------------------------------------- 事故資料
def _year_chunks(year: str):
    """逐塊讀某年原始檔；資料夾不存在時直接讀 ZIP。"""
    from pipeline import city_run

    folder = ROOT / "raw" / f"npa_{year}"
    use = city_run.RAW_USECOLS
    if folder.exists():
        for csv in sorted(folder.glob("*.csv")):
            if "A1" in csv.name or "A2" in csv.name:
                yield from city_run._iter_raw_chunks(csv, use)
        return
    with zipfile.ZipFile(ROOT / "raw" / f"npa_{year}_casualty.zip") as z:
        for name in sorted(n for n in z.namelist() if "交通事故資料" in n):
            yield from pd.read_csv(z.open(name), encoding="utf-8-sig", usecols=lambda c: c in use, chunksize=120_000, low_memory=False)


def build_case_cache(tick: Callable[[float, str, str], None]) -> None:
    """全國五年只讀一次，依縣市存成清理後的案件檔；之後計算各區都直接取用。"""
    from pipeline import city_run
    from web.cities import _load_registry

    labels = [str(c["label"]).replace("台", "臺") for c in _load_registry()["cities"]]
    parts: dict[str, list[pd.DataFrame]] = {c: [] for c in labels}
    years = [*TRAIN, LABEL]
    for i, year in enumerate(years):
        tick(5 + 4 * i, "load", f"首次使用：整理全國 {year} 年事故資料（{i + 1}/{len(years)}）…")
        n = 0
        for ch in _year_chunks(year):
            ch = ch.dropna(subset=["發生地點"]).astype(str).drop_duplicates(KEYS)
            city = ch["發生地點"].str.replace("台", "臺", regex=False).str.extract(f"({'|'.join(labels)})", expand=False)
            for c, sub in ch.groupby(city):
                parts[c].append(sub.assign(roc_year=year))
            n += len(ch)
        if n == 0:
            raise RuntimeError(f"讀不到 {year} 年事故資料")
    CASE_DIR.mkdir(parents=True, exist_ok=True)
    for c, ps in parts.items():
        tmp = CASE_DIR / f"{c}.tmp"
        city_run._clean_raw(pd.concat(ps, ignore_index=True)).to_parquet(tmp, index=False)
        tmp.replace(CASE_DIR / f"{c}.parquet")


def load_cases(city_id: str, city_label: str, tick) -> pd.DataFrame:
    clean = ROOT / "clean" / "cases_tainan.parquet"
    if city_id == "tainan" and clean.exists():
        c = pd.read_parquet(clean)
        return c[c["usable_coord"].fillna(False).astype(bool)]
    path = CASE_DIR / f"{city_label.replace('台', '臺')}.parquet"
    if not path.exists() or "速限" not in pq.read_schema(path).names:
        build_case_cache(tick)
    return pd.read_parquet(path)


# ---------------------------------------------------------------- 模型
def fit_environment(target: pd.DataFrame, others: pd.DataFrame) -> tuple[np.ndarray, float]:
    """回傳（四年合計的環境基準 μ、離散參數 φ）；係數只由其他行政區學來。"""
    import model_select as ms
    from sklearn.linear_model import PoissonRegressor
    from sklearn.preprocessing import StandardScaler

    f = pd.concat([target.assign(district="__target__"), others], ignore_index=True)
    tot = sum(f[f"y_{y}"].to_numpy(float) for y in TRAIN)
    g, nbc = ms.add_neighbors(f, tot)
    X = np.log1p(g[ms.NET + nbc].fillna(0).clip(lower=0))
    te = (f.district == "__target__").to_numpy()
    sc = StandardScaler().fit(X[~te])
    mu = PoissonRegressor(alpha=0.01, max_iter=1000).fit(sc.transform(X[~te]), tot[~te]).predict(sc.transform(X[te]))
    mu = np.maximum(mu * tot[te].sum() / mu.sum(), 1e-6)  # 以本區訓練期總量校準
    return mu, ms.nb_phi(tot[te], mu)


def road_class(hw: str) -> str:
    """與 notebooks/02_osm_snap.py 相同分級。"""
    hw = hw.replace("_link", "")
    return {"motorway": "快速／聯外", "trunk": "快速／聯外", "primary": "主要幹道", "secondary": "主要幹道",
            "tertiary": "次要道路", "unclassified": "次要道路", "residential": "巷道／住區", "living_street": "巷道／住區"}.get(hw, "其他")


def capture_of(feat: pd.DataFrame, phi: float) -> dict:
    import backtest_cities as bt

    y, L = feat[f"y_{LABEL}"].to_numpy(float), feat["length_m"].to_numpy(float)
    scores = {"model": feat["r"], "hotspot112": feat["y_112"], "hotspot113": feat["y_113"],
              "pure_model": feat["mu_nb"], "pure_history": feat["y_train"]}
    cap = {"model_version": "v2", "model_used": "跨區環境基準＋EB", "phi": phi, "phi_train_only": phi, "n_segments": len(feat),
           "train_years": TRAIN, "train_label": "110–113", "predict_year": LABEL, "rank_basis": "per_site", "label_available": y.sum() > 0}
    for pct in bt.PCTS:
        key = int(pct * 100)
        for n, s in scores.items():
            h = bt.top_weight(s.to_numpy(float), pct)  # 同分取期望值
            cap[f"Capture_{n}_{key}pct"] = round(float((h * y).sum() / max(y.sum(), 1)), 4)
            if n == "model":
                cap[f"length_coverage_model_{key}pct"] = round(float((h * L).sum() / L.sum()), 4)
        cap[f"Capture_random_{key}pct_mean"] = pct
    cap["label_available"] = bool(cap["label_available"])
    cap["disclaimer"] = ("Capture 不是分類準確率，而是「用某種排序取前 k%」能涵蓋多少 114 年實際傷亡事故。"
                         "訓練只用 110–113，114 只當答案；雙向道路只算一次，同分取期望值。CMF 僅供排序參考。")
    return cap


def missed_of(feat: pd.DataFrame) -> dict:
    """漏網：113 熱點未進前 10%、模型有納入、114 仍發生；與內建永康同規則。"""
    k = int(np.ceil(0.10 * len(feat)))
    d = feat.assign(rank_model=feat["r"].rank(ascending=False, method="min"), rank_hot=feat["y_113"].rank(ascending=False, method="min"))
    live = d[d["y_114"] > 0]
    pick, mode = live[live["in_model_top10"] & (live["rank_hot"] > k)].nlargest(5, "y_114"), "classic_miss"
    story = None
    if pick.empty:
        pick, mode = live.assign(gap=live.rank_hot - live.rank_model).nlargest(5, "gap"), "rank_gap_fallback"
        story = "本區沒有「113 熱點未進前 10%、模型卻有納入」的典型漏網點；這裡列出模型排名比 113 熱點前進最多的地點。"
    if pick.empty:
        pick, mode, story = d.nlargest(1, "r"), "none", "本區 114 年沒有可對照的事故，僅列出模型風險最高的地點。"
    cols = {"segment_id": str, "name": str, "unit_type": str, "y_112": int, "y_113": int, "y_114": int, "eb": float,
            "rank_model": int, "rank_hot": int, "pct_motorcycle": float, "pct_no_signal": float, "pct_night": float}
    rows = [{c: t(r[c]) for c, t in cols.items()} for _, r in pick.iterrows()]
    out = {**rows[0], "mode": mode, "n": len(rows), "cases": rows, "rule": "先用 110–113 排序，再看 114。"}
    return {**out, "story": story} if story else out


def compute(city_id: str, city_label: str, district: str, tick) -> dict:
    import backtest_cities as bt
    import geopandas as gpd
    import model_select as ms
    from web.data_loader import build_junction_name_map, fill_blank_segment_names, place_label

    label = city_label.replace("台", "臺") + district
    net = pd.read_parquet(NET_FILE)
    others = net[net["district"] != label]
    cases = load_cases(city_id, city_label, tick)

    tick(28, "osm", f"取得 {label} 完整路網…")
    place = f"{district}, {city_label.replace('台', '臺')}, Taiwan"
    units, area = bt.build_units(place)
    tick(40, "osm", f"計算 {len(units)} 處的路網特徵…")
    f = pd.DataFrame(ms.add_network_features(units, place).drop(columns="geometry"))

    tick(50, "cluster", "事故吸附到路口／路段…")
    g = bt.snap(cases[cases["roc_year"].astype(str).isin([*TRAIN, LABEL])], units, area)
    s = g[g["unit"].notna()].copy()
    s["unit"], s["roc_year"] = s["unit"].astype(int), s["roc_year"].astype(str)
    for y in [*TRAIN, LABEL]:
        f[f"y_{y}"] = s[s.roc_year == y].groupby("unit").size().reindex(f.index, fill_value=0).astype(int)
    f["y_train"] = f[[f"y_{y}" for y in TRAIN]].sum(axis=1)
    if f["y_train"].sum() == 0:
        raise ValueError(f"{label} 在 110–113 年沒有可用事故")

    tick(62, "model", "以其他行政區學環境基準，再做 EB…")
    mu, phi = fit_environment(f, others)
    years = len(TRAIN)
    w = 1 / (1 + mu / phi)
    f["mu_nb"] = mu / years
    f["eb"] = (w * mu + (1 - w) * f["y_train"]) / years
    f["r"], f["psi"] = f["eb"], f["eb"] - f["mu_nb"]

    tick(75, "features", "事故型態與地名…")
    tr = s[s.roc_year != LABEL]  # 型態占比只取訓練年
    for out, col in FLAG_COLS.items():
        f[out] = pd.to_numeric(tr[col], errors="coerce").groupby(tr["unit"]).mean().reindex(f.index).fillna(0) if col in tr else 0.0
    form = ["pct_sideswipe", "pct_rear_end", "pct_angle", "pct_other_crash"]
    f[form] = f[form].div(f[form].sum(axis=1).replace(0, 1), axis=0)
    for out, d in (("severity_train", tr), ("severity_114", s[s.roc_year == LABEL])):
        f[out] = d.groupby("unit")["severity_S"].sum().reindex(f.index, fill_value=0).astype(float)

    ix = f["unit_type"] == "intersection"
    f["segment_id"] = [f"IX{i:05d}" if k else f"S{i:06d}" for i, k in zip(f.index, ix)]
    ll = gpd.GeoSeries(units.geometry.values, crs=bt.CRS).to_crs(4326)
    mid = gpd.GeoSeries(gpd.points_from_xy(f.cx, f.cy), crs=bt.CRS).to_crs(4326)
    f["lat"], f["lon"] = mid.y.to_numpy(), mid.x.to_numpy()
    d = 0.00018  # 路口以短線段表示中心
    f["wkt"] = [f"LINESTRING ({p.x - d} {p.y}, {p.x + d} {p.y})" if k else q.wkt for p, q, k in zip(mid, ll, ix)]
    f["osm_name"] = units["name"].to_numpy()
    segs = f[["segment_id", "unit_type", "wkt"]].assign(name=f["osm_name"])
    f["junction_name"] = f["segment_id"].map(build_junction_name_map(segs)).fillna("")
    f["name"] = fill_blank_segment_names(segs)["name"].to_numpy()
    f["name"] = f.apply(place_label, axis=1)
    f["road_class"] = ["交叉口" if k else road_class(h) for k, h in zip(ix, units["highway"])]
    f["lanes"] = f["lanes"].fillna(2.0)
    f["speed_median"] = pd.to_numeric(tr["速限"], errors="coerce").groupby(tr["unit"]).median().reindex(f.index).fillna(0)
    f["near_school"] = f["ped_phase"] = 0
    f["sample_insufficient"] = (f["y_train"] < 5).astype(int)
    return {"feat": f, "phi": float(phi), "n_cases": len(g),
            "snap_rate": round(float(g["unit"].notna().mean()), 4)}
