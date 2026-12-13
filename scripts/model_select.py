"""挑選較好的風險模型：先以 113 年挑（只用 110–112），選定後才以 114 年驗證一次。

EB 類：某區的環境基準由其他 21 區學來，該區自己的歷史只透過收縮進來。
直接學習類：學「過去件數＋環境 → 隔年件數」，訓練標籤都早於要預測的年份。
用法：.venv\\Scripts\\python.exe scripts\\model_select.py --counts-cache A --unit-cache C [--poi-dir B] [--final]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy.spatial import cKDTree
from scipy.special import gammaln

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest_cities as bt  # noqa: E402

YEARS = ("110", "111", "112", "113", "114")
RANK = {"motorway": 6, "trunk": 5, "primary": 4, "secondary": 3, "tertiary": 2, "unclassified": 1, "residential": 0, "living_street": 0}
POI_TAGS = {
    "school": {"amenity": ["school", "kindergarten", "college", "university"]},
    "food": {"amenity": ["restaurant", "cafe", "fast_food", "bar", "marketplace"]},
    "shop": {"shop": True},
    "fuel_park": {"amenity": ["fuel", "parking"]},
    "health": {"amenity": ["hospital", "clinic"]},
    "transit": {"highway": ["bus_stop"], "railway": ["station", "halt"]},
}


def road_rank(v) -> float:
    return float(RANK.get(str(bt._first(v)).replace("_link", ""), 0))


def lanes_of(v) -> float:
    try:
        return float(str(bt._first(v)).split(";")[0])
    except ValueError:
        return np.nan


def add_network_features(units: gpd.GeoDataFrame, place: str) -> gpd.GeoDataFrame:
    import osmnx as ox

    G = ox.convert.to_undirected(ox.graph_from_place(place, network_type="drive", simplify=True))
    nodes, edges = ox.graph_to_gdfs(G)
    nodes, edges = nodes.to_crs(bt.CRS), edges.to_crs(bt.CRS).reset_index()
    edges = edges[edges["highway"].map(lambda v: str(bt._first(v))).isin(bt.KEEP)].reset_index(drop=True)
    edges["rank"], edges["lanes_n"] = edges.highway.map(road_rank), edges.get("lanes", pd.Series(index=edges.index)).map(lanes_of)
    u = units.copy()
    c = gpd.GeoDataFrame(geometry=[g if g.geom_type == "Point" else g.interpolate(0.5, normalized=True) for g in u.geometry], crs=bt.CRS)
    # 路段：取中點所在道路；路口：取相連各路臂
    near = gpd.sjoin_nearest(c, edges[["rank", "lanes_n", "geometry"]])
    near = near[~near.index.duplicated()]
    u["rank_max"] = u["rank_sum"] = near["rank"].reindex(u.index)
    u["rank_min"], u["lanes"] = near["rank"].reindex(u.index), near["lanes_n"].reindex(u.index)
    arms = pd.concat([edges[["u", "rank", "lanes_n"]].rename(columns={"u": "node"}), edges[["v", "rank", "lanes_n"]].rename(columns={"v": "node"})])
    a = arms.groupby("node").agg(mx=("rank", "max"), mn=("rank", "min"), sm=("rank", "sum"), ln=("lanes_n", "max"))
    ix_nodes = nodes[nodes["street_count"].fillna(0) >= 3].index
    ii = u.index[u.unit_type == "intersection"]
    assert len(ii) == len(ix_nodes)
    for col, src in (("rank_max", "mx"), ("rank_min", "mn"), ("rank_sum", "sm"), ("lanes", "ln")):
        u.loc[ii, col] = a[src].reindex(ix_nodes).to_numpy()
    sig = nodes[nodes.get("highway", pd.Series(index=nodes.index)).astype(str).str.contains("traffic_signals")]
    u["cx"], u["cy"] = c.geometry.x.values, c.geometry.y.values
    u["dist_signal"] = cKDTree(np.c_[sig.geometry.x, sig.geometry.y]).query(u[["cx", "cy"]])[0] if len(sig) else 5000.0
    u["dist_signal"] = u.dist_signal.clip(upper=2000)
    xy = u[["cx", "cy"]].to_numpy()
    nx_ = cKDTree(np.c_[nodes.loc[ix_nodes].geometry.x, nodes.loc[ix_nodes].geometry.y])
    art = edges[edges["rank"] >= 3]
    for r in (200, 500):
        u[f"ix_{r}"] = nx_.query_ball_point(xy, r, return_length=True)
    u["dist_art"] = gpd.sjoin_nearest(c, art[["geometry"]], distance_col="d").groupby(level=0).d.first().reindex(u.index).clip(upper=3000) if len(art) else 3000.0
    return u


def add_poi(f: pd.DataFrame, poi_file: Path) -> pd.DataFrame:
    """周邊 100／300 公尺內的設施數（OpenStreetMap，事先下載成檔）。"""
    p, xy = pd.read_parquet(poi_file), f[["cx", "cy"]].to_numpy()
    for name, tags in POI_TAGS.items():
        hit = np.zeros(len(p), bool)
        for k, v in tags.items():
            hit |= (p[k] != "nan").to_numpy() if v is True else p[k].isin(v).to_numpy()
        for r in (100, 300):
            f[f"poi_{name}_{r}"] = cKDTree(p.loc[hit, ["x", "y"]]).query_ball_point(xy, r, return_length=True) if hit.any() else 0
    return f


def load_all(counts_cache: str, unit_cache: str) -> pd.DataFrame:
    p = Path(unit_cache)
    if p.exists():
        return pd.read_parquet(p)
    counts, out = pd.read_parquet(counts_cache), []
    for city, dist in bt.PLACES:
        place, d = f"{dist}, {city}, Taiwan", city + dist
        units, _ = bt.build_units(place)
        f = pd.DataFrame(add_network_features(units, place).drop(columns="geometry"))
        c = counts[counts.district == d].reset_index(drop=True)
        assert len(c) == len(f) and np.allclose(c.length_m, f.length_m) and np.allclose(c.cx, f.cx)  # 單元順序一致
        for y in YEARS:
            f[f"y_{y}"] = c[f"y_{y}"]
        out.append(f.assign(district=d))
        print("特徵", d, len(f), flush=True)
    df = pd.concat(out, ignore_index=True)
    df.to_parquet(p, index=False)
    return df


NET = ["is_intersection_unit", "length_m", "degree_proxy", "oneway", "rank_max", "rank_min", "rank_sum", "lanes",
       "dist_signal", "dist_art", "ix_200", "ix_500"]
POI = [f"poi_{n}_{r}" for n in POI_TAGS for r in (100, 300)]


def add_neighbors(f: pd.DataFrame, y: np.ndarray) -> tuple[pd.DataFrame, list[str]]:
    """周邊事故（扣掉自己），以及全區平均；都只用訓練期。"""
    f, cols = f.copy(), []
    for d, ix in f.groupby("district").groups.items():
        xy, yy = f.loc[ix, ["cx", "cy"]].to_numpy(), y[ix]
        t = cKDTree(xy)
        prev = np.zeros(len(ix))
        for r in (60, 150, 300, 800):
            nb = t.query_ball_point(xy, r)
            s = np.array([yy[j].sum() for j in nb]) - yy
            f.loc[ix, f"nb_{r}"] = s - prev  # 環狀，不重複
            f.loc[ix, f"nbn_{r}"] = [len(j) - 1 for j in nb]
            prev = s
        f.loc[ix, "area_rate"] = yy.mean()
    for r in (60, 150, 300, 800):
        cols += [f"nb_{r}", f"nbn_{r}"]
    return f, cols + ["area_rate"]


def oof_mu(f: pd.DataFrame, cols: list[str], y: np.ndarray, kind: str) -> np.ndarray:
    """每個行政區的基準值都由「其他行政區」學來。"""
    import lightgbm as lgb
    from sklearn.linear_model import PoissonRegressor
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    mu = np.zeros(len(f))
    for d in f.district.unique():
        te = (f.district == d).to_numpy()
        if kind == "lgbm":
            m = lgb.LGBMRegressor(objective="poisson", n_estimators=300, learning_rate=0.04, num_leaves=15, min_child_samples=80,
                                  subsample=0.8, subsample_freq=1, colsample_bytree=0.7, reg_lambda=5, random_state=42, n_jobs=4, verbose=-1)
            m.fit(f.loc[~te, cols], y[~te])
            mu[te] = m.predict(f.loc[te, cols])
        else:
            X = np.log1p(f[cols].fillna(0).clip(lower=0))
            m = make_pipeline(StandardScaler(), PoissonRegressor(alpha=0.01, max_iter=1000)).fit(X[~te], y[~te])
            mu[te] = m.predict(X[te])
        mu[te] *= y[te].sum() / mu[te].sum()  # 以該區訓練期總量校準
    return np.maximum(mu, 1e-6)


def nb_phi(y: np.ndarray, mu: np.ndarray) -> float:
    """負二項離散參數最大概似估計。"""
    def nll(lp):
        p = np.exp(lp)
        return -np.sum(gammaln(y + p) - gammaln(p) + p * np.log(p / (p + mu)) + y * np.log(mu / (p + mu)))
    return float(np.exp(minimize_scalar(nll, bounds=(-4, 5), method="bounded").x))


def eb(y: np.ndarray, mu: np.ndarray, district: np.ndarray) -> np.ndarray:
    out = np.zeros(len(y))
    for d in np.unique(district):
        k = district == d
        p = nb_phi(y[k], mu[k])
        out[k] = (p + y[k]) * mu[k] / (p + mu[k])
    return out


def smooth(f: pd.DataFrame, h: np.ndarray) -> np.ndarray:
    from test_more_years import smooth as sm
    return sm(f, h)


def lag_frame(f: pd.DataFrame, target: str, lags: int) -> tuple[pd.DataFrame, list[str]]:
    """預測 target 年所用的特徵；只讀 target 之前的 lags 年。"""
    past = [f[f"y_{y}"].to_numpy(float) for y in reversed(YEARS) if y < target][:lags]
    g, cols = add_neighbors(f, sum(past) / len(past))
    for i, p in enumerate(past):
        g[f"lag{i+1}"] = p
    g["hist"] = sum(past) / len(past)
    g["near"] = smooth(f, g["hist"].to_numpy())
    return g, [*cols, *(f"lag{i+1}" for i in range(len(past))), "hist", "near"]


def direct(f: pd.DataFrame, target: str, lags: int, extra: list[str]) -> np.ndarray:
    """直接學「過去件數＋環境 → 隔年件數」；訓練標籤都早於 target。"""
    import lightgbm as lgb
    tr = [y for i, y in enumerate(YEARS) if i >= lags and y < target]
    assert tr, "年份不足"
    X, y, cols = [], [], None
    for t in tr:
        g, cols = lag_frame(f, t, lags)
        X.append(g[cols + extra]); y.append(f[f"y_{t}"].to_numpy(float))
    g, _ = lag_frame(f, target, lags)
    p = np.zeros(len(f))
    for seed in range(5):
        m = lgb.LGBMRegressor(objective="poisson", n_estimators=250, learning_rate=0.03, num_leaves=12, min_child_samples=150, subsample=0.8,
                              subsample_freq=1, colsample_bytree=0.6, reg_lambda=10, random_state=seed, n_jobs=4, verbose=-1)
        p += m.fit(pd.concat(X), np.concatenate(y)).predict(g[cols + extra]) / 5
    return p


def candidates(f: pd.DataFrame, target: str) -> dict[str, np.ndarray]:
    """各方案的期望年件數，只用 target 之前的資料。"""
    past = [f[f"y_{y}"].to_numpy(float) for y in reversed(YEARS) if y < target]
    d, n = f.district.to_numpy(), len(past)
    tot = sum(past)
    out = {"去年熱點": past[0], "近兩年歷史": (past[0] + past[1]) / 2, "全部年歷史": tot / n,
           "全部年歷史＋鄰近": tot / n + 0.1 * smooth(f, tot / n)}
    g, nbc = add_neighbors(f, tot)
    sets, extra = {"路網": NET, "路網＋鄰近": NET + nbc}, {"": [], "＋路網": NET}
    if POI[0] in f:
        sets |= {"路網＋設施": NET + POI, "路網＋設施＋鄰近": NET + POI + nbc}
        extra["＋路網＋設施"] = NET + POI
    for name, cols in sets.items():
        for kind in ("glm", "lgbm"):
            out[f"EB {kind} {name}"] = eb(tot, oof_mu(g, cols, tot, kind), d) / n
    for name, ex in extra.items():
        out[f"直接學習 2年{name}"] = direct(f, target, 2, ex)
    for k in ([*out][-1], f"EB lgbm {[*sets][-1]}"):
        out[f"平均：全部年歷史＋{k}"] = (out["全部年歷史"] + out[k]) / 2
    return out


def score(f: pd.DataFrame, preds: dict, target: str) -> pd.DataFrame:
    y, L, rows = f[f"y_{target}"].to_numpy(float), f.length_m.to_numpy(), []
    for n, p in preds.items():
        for by, s in (("每處", p), ("每公尺", p / L)):
            caps, ln = {q: [] for q in (0.05, 0.1, 0.2)}, []
            for city, dist in bt.PLACES:
                m = (f.district == city + dist).to_numpy()
                for q in caps:
                    w = bt.top_weight(s[m], q)
                    caps[q].append((w * y[m]).sum() / y[m].sum())
                    if q == 0.1:
                        ln.append((w * L[m]).sum() / L[m].sum())
            rows.append({"方案": n, "排序": by, "永康@10": caps[0.1][0], **{f"21區@{int(q*100)}": np.mean(v[1:]) for q, v in caps.items()},
                         "路長占比": np.mean(ln[1:]), "MAE": np.abs(p - y).mean()})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--counts-cache", required=True, help="test_more_years.py 產生的五年件數")
    ap.add_argument("--poi-dir", help="各區設施檔；不給就只用路網")
    ap.add_argument("--unit-cache", required=True)
    ap.add_argument("--final", action="store_true", help="選定方案後才用：看 114 年")
    a = ap.parse_args()
    f = load_all(a.counts_cache, a.unit_cache)
    if a.poi_dir:
        f = pd.concat([add_poi(f[f.district == c + d].reset_index(drop=True), Path(a.poi_dir) / f"{c}{d}.parquet") for c, d in bt.PLACES], ignore_index=True)
    t = "114" if a.final else "113"
    print(score(f, candidates(f, t), t).sort_values("21區@10", ascending=False).round(4).to_string())
