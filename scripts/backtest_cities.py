"""跨縣市無洩漏回測：只用 112–113 年訓練，114 年只當答案。

與 user_projects 內的縣市包不同之處：
1. 訓練完全不看 114（縣市包的 y_train 含 114）。
2. 候選清單＝行政區「完整路網」，不是「曾出過事故的地點」（後者會偷看到 114 年才出事的地點）。
3. 以行政區邊界篩事故，不靠地址文字比對行政區名。
4. 雙向道路只算一次，並把前後兩個方向的事故合併。
同分時取隨機排序的期望值，不讓檔案順序影響結果。

用法：.venv\\Scripts\\python.exe scripts\\backtest_cities.py [--raw-cache 檔案.parquet]
輸出：risk/backtest_cities.json、risk/backtest_cities.csv（不改動任何既有成果）
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import warnings
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline import city_run  # noqa: E402

warnings.filterwarnings("ignore")
CRS = "EPSG:3826"
IX_M, SEG_M, MAX_SEG_M = 25.0, 30.0, 100.0  # 與 notebooks/02_osm_snap.py 相同
PCTS = (0.10, 0.20, 0.30)
N_BOOT = 2000
SEED = 42
KEEP = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
    "living_street", "primary_link", "secondary_link", "tertiary_link", "trunk_link", "motorway_link",
}
PLACES = [
    ("臺南市", "永康區"), ("臺北市", "中山區"), ("基隆市", "仁愛區"), ("新北市", "板橋區"),
    ("桃園市", "桃園區"), ("新竹市", "東區"), ("新竹縣", "竹北市"), ("苗栗縣", "苗栗市"),
    ("臺中市", "西屯區"), ("彰化縣", "彰化市"), ("南投縣", "南投市"), ("雲林縣", "斗六市"),
    ("嘉義市", "西區"), ("嘉義縣", "太保市"), ("高雄市", "三民區"), ("屏東縣", "屏東市"),
    ("宜蘭縣", "宜蘭市"), ("花蓮縣", "花蓮市"), ("臺東縣", "臺東市"), ("澎湖縣", "馬公市"),
    ("金門縣", "金城鎮"), ("連江縣", "南竿鄉"),
]
# 主作品 NB 特徵中，各縣市都能以相同方式取得者（近學校、行人時相、速限各縣市無一致來源，未用）
CRASH_FLAGS = {
    "pct_no_signal": "no_signal", "pct_intersection": "is_intersection", "pct_night": "is_night",
    "pct_rain": "is_rain", "pct_motorcycle": "pct_motorcycle", "pct_pedestrian": "pct_pedestrian",
    "pct_car": "pct_car", "pct_poor_sight": "poor_sight",
}
STRUCT = ["degree_proxy", "bearing", "ix_density_per_km", "oneway", "is_intersection_unit"]


# ---------------------------------------------------------------- 資料
def build_raw_cache(path: Path) -> pd.DataFrame:
    """全國 112–114 原始檔只讀一次，同一案件（同時間同座標）留第一筆。"""
    if path.exists():
        return pd.read_parquet(path)
    parts = []
    for year in ("112", "113", "114"):
        for csv in sorted((ROOT / "raw" / f"npa_{year}").glob(f"{year}年度A*.csv")):
            n0 = len(parts)
            for ch in city_run._iter_raw_chunks(csv, city_run.RAW_USECOLS):
                ch = ch.dropna(subset=["發生地點"]).astype(str)
                ch = ch.drop_duplicates(["發生日期", "發生時間", "事故類別名稱", "經度", "緯度"])
                parts.append(ch.assign(roc_year=year))
            if len(parts) == n0:
                raise RuntimeError(f"讀不到資料：{csv}")
            print("讀取", csv.name, flush=True)
    df = pd.concat(parts, ignore_index=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)
    return df


def load_city_cases(raw: pd.DataFrame, city: str) -> pd.DataFrame:
    """沿用 city_run 的清理（去重、旗標），只把讀檔換成快取。"""

    def from_cache(csv: Path, _cols):
        if "A1" in csv.name:  # 每年只回傳一次
            yield raw[raw["roc_year"] == csv.name[:3]].drop(columns="roc_year")

    orig = city_run._iter_raw_chunks
    city_run._iter_raw_chunks = from_cache
    try:
        return city_run._load_raw_cases(city)
    finally:
        city_run._iter_raw_chunks = orig


def _first(v):
    # OSMnx 合併路段時以 set 收集屬性，順序每次不同；固定取排序後第一個，結果才可重現
    return (sorted(v, key=str)[0] if v else None) if isinstance(v, list) else v


def build_units(place: str, undirected: bool = True):
    """完整路網單元：路口（街道數≥3）＋切成 ≤100m 的路段。"""
    import osmnx as ox
    from shapely.ops import substring

    ox.settings.use_cache = True
    ox.settings.log_console = False
    area = ox.geocode_to_gdf(place)
    G = ox.graph_from_place(place, network_type="drive", simplify=True)
    if undirected:
        G = ox.convert.to_undirected(G)
    nodes, edges = ox.graph_to_gdfs(G)
    nodes, edges = nodes.to_crs(CRS), edges.to_crs(CRS)
    edges = edges[edges["highway"].map(lambda v: str(_first(v))).isin(KEEP)]

    ix = nodes[nodes["street_count"].fillna(0) >= 3]
    ixs = gpd.GeoDataFrame(
        {"unit_type": "intersection", "length_m": IX_M * 2, "oneway": 0,
         "degree_proxy": ix["street_count"].astype(float).values, "bearing": 0.0, "ix_density_per_km": 0.0,
         "name": "", "highway": ""},
        geometry=ix.geometry.values, crs=CRS,
    )
    rows = []
    names = edges["name"] if "name" in edges else pd.Series("", index=edges.index)
    for geom, oneway, nm, hw in zip(edges.geometry, edges["oneway"], names, edges["highway"]):
        nm = _first(nm)
        nm = nm if isinstance(nm, str) else ""
        for line in getattr(geom, "geoms", [geom]):
            if line.length < 5:
                continue
            n = 1 if line.length <= MAX_SEG_M * 1.5 else int(np.ceil(line.length / MAX_SEG_M))
            for i in range(n):
                part = line if n == 1 else substring(line, i / n * line.length, (i + 1) / n * line.length)
                if part.length > 1:
                    (x0, y0), (x1, y1) = part.coords[0], part.coords[-1]
                    rows.append((part.length, int(bool(_first(oneway))),
                                 np.degrees(np.arctan2(x1 - x0, y1 - y0)) % 180, part, nm, str(_first(hw))))
    segs = gpd.GeoDataFrame(
        {"unit_type": "segment", "length_m": [r[0] for r in rows], "oneway": [r[1] for r in rows],
         "degree_proxy": 2.0, "bearing": [r[2] for r in rows],
         "name": [r[4] for r in rows], "highway": [r[5] for r in rows]},
        geometry=[r[3] for r in rows], crs=CRS,
    )
    near = gpd.sjoin(gpd.GeoDataFrame(geometry=segs.buffer(30), crs=CRS), ixs[["geometry"]], how="inner")
    segs["ix_density_per_km"] = near.groupby(level=0).size().reindex(segs.index, fill_value=0) / (segs.length_m / 1000)
    units = pd.concat([ixs, segs], ignore_index=True)
    units["is_intersection_unit"] = (units.unit_type == "intersection").astype(int)
    return units, area


def snap(cases: pd.DataFrame, units: gpd.GeoDataFrame, area: gpd.GeoDataFrame):
    c = cases.dropna(subset=["lat", "lon"]).reset_index(drop=True)
    g = gpd.GeoDataFrame(c, geometry=gpd.points_from_xy(c.lon, c.lat), crs="EPSG:4326")
    g = g[g.within(area.geometry.union_all())].to_crs(CRS).reset_index(drop=True)
    unit = pd.Series(np.nan, index=g.index)
    for kind, dist in (("intersection", IX_M), ("segment", SEG_M)):
        todo = g.loc[unit.isna(), ["geometry"]]
        hit = gpd.sjoin_nearest(todo, units.loc[units.unit_type == kind, ["geometry"]], max_distance=dist)
        hit = hit[~hit.index.duplicated()]
        unit.loc[hit.index] = hit["index_right"].astype(float)
    g["unit"] = unit
    return g


def make_features(units: gpd.GeoDataFrame, g: gpd.GeoDataFrame) -> pd.DataFrame:
    f = pd.DataFrame(units.drop(columns="geometry"))
    s = g[g.unit.notna()].copy()
    s["unit"] = s["unit"].astype(int)
    for y in ("112", "113", "114"):
        f[f"y_{y}"] = s[s.roc_year == y].groupby("unit").size().reindex(f.index, fill_value=0)
    f["y_train"] = f.y_112 + f.y_113
    tr = s[s.roc_year != "114"]  # 事故型態占比只取訓練年
    for out, col in CRASH_FLAGS.items():
        f[out] = pd.to_numeric(tr[col], errors="coerce").groupby(tr["unit"]).mean().reindex(f.index).fillna(0)
    return f


# ---------------------------------------------------------------- 模型
def eb_main(f: pd.DataFrame) -> np.ndarray:
    """主作品公式（notebooks/04）：NB 基準＋EB 收縮。只讀訓練期欄位。"""
    from sklearn.linear_model import PoissonRegressor
    from sklearn.preprocessing import StandardScaler

    X = StandardScaler().fit_transform(f[[*CRASH_FLAGS, *STRUCT]].astype(float))
    L, y = f.length_m.to_numpy(), f.y_train.to_numpy(float)
    m = PoissonRegressor(alpha=1.0, max_iter=800).fit(X, y / L)
    mu = np.maximum(m.predict(X) * L, 1e-6)
    phi = max(mu.mean() ** 2 / max(np.var(y - mu) - mu.mean(), 1e-3), 0.5)
    w = 1 / (1 + mu / phi)
    return w * mu + (1 - w) * y


def eb_pack(f: pd.DataFrame) -> np.ndarray:
    """縣市專案現行公式（pipeline/city_run）：全區固定事故率＋收縮。"""
    L, y = f.length_m.to_numpy(), f.y_train.to_numpy(float)
    mu = np.maximum(y.sum() / L.sum() * L, 1e-6)
    phi = max(np.var(y - mu) / mu.mean(), 1.0)
    w = mu / (mu + phi)
    return w * mu + (1 - w) * y


def top_weight(score: np.ndarray, pct: float) -> np.ndarray:
    """各單元進入前 pct 的機率；同分平均分攤名額。"""
    score = np.round(np.asarray(score, float), 12)
    k = int(np.ceil(pct * len(score)))
    cut = np.sort(score)[::-1][k - 1]
    above, tie = score > cut, score == cut
    return above + tie * (k - above.sum()) / tie.sum()


def evaluate(f: pd.DataFrame) -> dict:
    L, y = f.length_m.to_numpy(), f.y_114.to_numpy(float)
    eb, ebp = eb_main(f), eb_pack(f)
    scores = {
        "model": eb / L, "pack_model": ebp / L, "history": f.y_train / L, "hot113": f.y_113 / L, "hot112": f.y_112 / L,
    }
    out = {"n_units": len(f), "cases_train": int(f.y_train.sum()), "cases_114": int(y.sum()), "capture": {}, "ci": {}}
    rng = np.random.default_rng(SEED)
    boot = rng.multinomial(len(y), np.full(len(y), 1 / len(y)), size=N_BOOT).astype(float)
    den = boot @ y
    for p in PCTS:
        key = f"{int(p * 100)}"
        hit = {n: top_weight(s, p) * y for n, s in scores.items()}
        out["capture"][key] = {n: float(h.sum() / y.sum()) for n, h in hit.items()}
        bs = {n: (boot @ h) / den for n, h in hit.items()}
        ci = {"model": bs["model"]}
        for other in ("history", "hot113", "pack_model"):
            ci[f"model-{other}"] = bs["model"] - bs[other]
        out["ci"][key] = {n: [float(q) for q in np.nanpercentile(v, [2.5, 97.5])] for n, v in ci.items()}
    out["mae"] = {
        "model": float(np.abs(eb / 2 - y).mean()), "pack_model": float(np.abs(ebp / 2 - y).mean()),
        "history": float(np.abs(f.y_train / 2 - y).mean()), "hot113": float(np.abs(f.y_113 - y).mean()),
    }
    return out


def summarize(rows: list[dict]) -> dict:
    """跨縣市平均與信賴區間（以縣市為單位重抽）；永康是開發區，不列入。"""
    use = [r for r in rows if r["district"] != "永康區"]
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(use), size=(10000, len(use)))
    out = {"n_cities": len(use), "note": "不含永康（模型開發區）"}
    for p in ("10", "20", "30"):
        cap = {m: np.array([r["capture"][p][m] for r in use]) for m in use[0]["capture"][p]}
        d = {"mean": {m: float(v.mean()) for m, v in cap.items()}}
        for other in ("history", "hot113"):
            diff = cap["model"] - cap[other]
            lo, hi = np.percentile(diff[idx].mean(axis=1), [2.5, 97.5])
            d[f"model-{other}"] = {
                "mean": float(diff.mean()), "ci95": [float(lo), float(hi)],
                "n_better": int((diff > 1e-9).sum()), "n_worse": int((diff < -1e-9).sum()),
                "n_signif_better": sum(r["ci"][p][f"model-{other}"][0] > 0 for r in use),
                "n_signif_worse": sum(r["ci"][p][f"model-{other}"][1] < 0 for r in use),
            }
        out[p] = d
    out["mae_mean"] = {m: float(np.mean([r["mae"][m] for r in use])) for m in use[0]["mae"]}
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-cache", default=str(Path(tempfile.gettempdir()) / "npa_112_114_cases.parquet"))
    args = ap.parse_args()
    raw = build_raw_cache(Path(args.raw_cache))
    rows, yongkang_directed = [], None
    for city, dist in PLACES:
        place = f"{dist}, {city}, Taiwan"
        units, area = build_units(place)
        cases = load_city_cases(raw, city)
        g = snap(cases, units, area)
        r = {"city": city, "district": dist, "cases_in_area": g.roc_year.value_counts().sort_index().to_dict(),
             "snap_rate": float(g.unit.notna().mean()), **evaluate(make_features(units, g))}
        rows.append(r)
        if dist == "永康區":  # 對照：雙向道路重複計算時的結果
            u2, _ = build_units(place, undirected=False)
            yongkang_directed = evaluate(make_features(u2, snap(cases, u2, area)))
        c = r["capture"]["10"]
        print(f"{city}{dist} n={r['n_units']} {r['cases_in_area']} 吸附{r['snap_rate']:.0%} "
              + " ".join(f"{k}={v:.3f}" for k, v in c.items()), flush=True)
    result = {
        "design": "訓練 112–113｜答案 114｜候選＝完整路網｜雙向道路只算一次｜同分取期望值",
        "n_boot": N_BOOT, "summary": summarize(rows), "cities": rows,
        "yongkang_double_counted_roads": yongkang_directed,
    }
    (ROOT / "risk" / "backtest_cities.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    flat = [{"縣市": r["city"], "行政區": r["district"], "單元數": r["n_units"], "訓練件數": r["cases_train"],
             "114件數": r["cases_114"], **{f"{m}@10%": round(v, 4) for m, v in r["capture"]["10"].items()},
             "模型-歷史": round(r["capture"]["10"]["model"] - r["capture"]["10"]["history"], 4),
             "模型-113熱點": round(r["capture"]["10"]["model"] - r["capture"]["10"]["hot113"], 4)} for r in rows]
    pd.DataFrame(flat).to_csv(ROOT / "risk" / "backtest_cities.csv", index=False, encoding="utf-8-sig")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
