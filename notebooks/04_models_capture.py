"""α4：跨區環境基準＋EB（四年歷史）、多門檻 Capture、敏感度、漏網／誤報。

方案以 113 年挑選、114 年驗證（scripts/model_select.py、scripts/verify_new_model.py）：
- 環境基準 μ：由其他 21 個行政區的路網與鄰近事故學來（永康不參與），不含自身歷史的變形。
- EB：永康 110–113 年自身件數向 μ 收縮，年化成「每處每年期望件數」。
- 排序：每處期望件數 r＝EB（不除以路長）。114 年只當答案。
需要 raw/extra/network_features.parquet（scripts/model_select.py 產生）。
"""

from __future__ import annotations

import json
import platform
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backtest_cities as bt  # noqa: E402
import model_select as ms  # noqa: E402

FEAT = ROOT / "features"
RISK = ROOT / "risk"
RISK.mkdir(exist_ok=True)

RANDOM_STATE = 42
N_JOBS = 1
DISTRICT = "臺南市永康區"
TRAIN = ["110", "111", "112", "113"]
FEATURE_LABEL = {
    "is_intersection_unit": "是否為路口", "length_m": "長度", "degree_proxy": "相連道路數", "oneway": "單行道",
    "rank_max": "最高道路等級", "rank_min": "最低道路等級", "rank_sum": "相連道路等級合計", "lanes": "車道數",
    "dist_signal": "距號誌距離", "dist_art": "距幹道距離", "ix_200": "200m 內路口數", "ix_500": "500m 內路口數",
    "area_rate": "全區平均件數",
    **{f"nb_{r}": f"周邊 {r}m 圈事故數（不含自己）" for r in (60, 150, 300, 800)},
    **{f"nbn_{r}": f"{r}m 內地點數" for r in (60, 150, 300, 800)},
}


def attach_network(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """永康單元對上路網特徵；回傳（永康、其他 21 區）。"""
    from scipy.spatial import cKDTree
    from shapely import wkt
    import geopandas as gpd

    net = pd.read_parquet(ROOT / "raw" / "extra" / "network_features.parquet")
    yk, others = net[net.district == DISTRICT].reset_index(drop=True), net[net.district != DISTRICT].reset_index(drop=True)
    segs = pd.read_parquet(FEAT / "segments.parquet").set_index("unit_id").loc[df["segment_id"]]
    g = gpd.GeoSeries(segs["wkt"].map(wkt.loads).values, crs="EPSG:4326").to_crs(bt.CRS)
    mid = [p.centroid if p.geom_type == "Polygon" else p.interpolate(0.5, normalized=True) for p in g]
    key = lambda x, y, t, L: np.c_[x, y, (np.asarray(t) == "intersection") * 1e4, np.asarray(L)]  # noqa: E731
    dist, ix = cKDTree(key(yk.cx, yk.cy, yk.unit_type, yk.length_m)).query(
        key([p.x for p in mid], [p.y for p in mid], df.unit_type, df.length_m))
    assert len(df) == len(yk) == len(set(ix)) and dist.max() < 1, f"路網特徵對不上：{len(df)} vs {len(yk)}，最遠 {dist.max():.1f}m"
    out = yk.loc[ix].reset_index(drop=True)
    for y in [*TRAIN, "114"]:
        out[f"y_{y}"] = df[f"y_{y}"].to_numpy()
    return out, others


def fit_model(df: pd.DataFrame) -> tuple[np.ndarray, float, dict]:
    """回傳（四年合計的環境基準 μ、φ、標準化係數）。"""
    from sklearn.linear_model import PoissonRegressor
    from sklearn.preprocessing import StandardScaler

    yk, others = attach_network(df)
    f = pd.concat([yk, others], ignore_index=True)
    tot = sum(f[f"y_{y}"].to_numpy(float) for y in TRAIN)
    g, nbc = ms.add_neighbors(f, tot)
    cols = ms.NET + nbc
    X = np.log1p(g[cols].fillna(0).clip(lower=0))
    te = (f.district == DISTRICT).to_numpy()
    sc = StandardScaler().fit(X[~te])
    m = PoissonRegressor(alpha=0.01, max_iter=1000).fit(sc.transform(X[~te]), tot[~te])
    mu = m.predict(sc.transform(X[te]))
    mu = np.maximum(mu * tot[te].sum() / mu.sum(), 1e-6)
    return mu, ms.nb_phi(tot[te], mu), {c: float(v) for c, v in zip(cols, m.coef_)}


def count_metrics(y_true, y_pred) -> dict:
    y_true = np.asarray(y_true, float)
    y_pred = np.asarray(y_pred, float)
    mae = float(np.mean(np.abs(y_true - y_pred)))
    rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))
    # Poisson deviance
    eps = 1e-9
    yp = np.maximum(y_pred, eps)
    yt = np.maximum(y_true, 0)
    dev = float(np.mean(2 * (yt * np.log((yt + eps) / yp) - (yt - yp))))
    return {"MAE": round(mae, 4), "RMSE": round(rmse, 4), "poisson_deviance": round(dev, 4)}


def main() -> None:
    df = pd.read_parquet(FEAT / "segment_features.parquet").reset_index(drop=True)
    df["length_m"] = df["length_m"].astype(float)
    assert (df["length_m"] > 0).all()
    years = len(TRAIN)
    mu_total, phi, coef = fit_model(df)
    df["mu_nb"] = mu_total / years
    w = 1.0 / (1.0 + mu_total / phi)
    df["eb"] = (w * mu_total + (1 - w) * df["y_train"]) / years  # 每處每年期望件數（非機率）
    df["r"] = df["eb"]
    df["hotspot_112"], df["hotspot_113"] = df["y_112"].astype(float), df["y_113"].astype(float)
    df["pure_history"], df["pure_model"] = df["y_train"] / years, df["mu_nb"]

    y, L = df["y_114"].to_numpy(float), df["length_m"].to_numpy()
    metrics = {
        "nb_vs_y114": count_metrics(y, df["mu_nb"]),
        "eb_vs_y114": count_metrics(y, df["eb"]),
        "history4_vs_y114": count_metrics(y, df["pure_history"]),
        "hotspot113_vs_y114": count_metrics(y, df["y_113"]),
        "note": "計數資料不以 R² 為主；報告 MAE／RMSE／Poisson deviance／Capture。",
        "zero_inflation_note": "大量路段 y_train=0；未做 ZINB，列為限制。",
        "length_note": "排序用每處期望件數，不除以路長；前 10% 的路長占比另列於 capture.json。",
        "sort_policy": "方案以 113 年挑選（只用 110–112），選定後以 114 年驗證。",
        "eb_definition": "EB 是估計的每處每年期望事故件數，用來降低小樣本波動；不是發生事故的機率。",
        "time_validation": "特徵與排序僅用 110–113；114 只用於 Capture／驗證（非隨機切分）。",
        "no_leakage": "環境基準不含自身事故型態占比；訓練不含 114 年。",
    }

    scores = {"model": df["eb"], "hotspot112": df["y_112"], "hotspot113": df["y_113"],
              "pure_model": df["mu_nb"], "pure_history": df["y_train"]}
    capture = {
        "model_version": "v2", "model_used": "跨區環境基準＋EB", "phi_train_only": float(phi), "n_segments": int(len(df)),
        "train_years": TRAIN, "train_label": "110–113", "rank_basis": "per_site",
    }
    rng = np.random.default_rng(RANDOM_STATE)
    boot = rng.multinomial(len(y), np.full(len(y), 1 / len(y)), size=bt.N_BOOT).astype(float)
    for pct in bt.PCTS:
        key = int(pct * 100)
        hit = {n: bt.top_weight(s.to_numpy(float), pct) for n, s in scores.items()}  # 同分取期望值
        for n, h in hit.items():
            capture[f"Capture_{n}_{key}pct"] = round(float((h * y).sum() / y.sum()), 4)
        capture[f"Capture_random_{key}pct_mean"] = pct
        capture[f"length_coverage_model_{key}pct"] = round(float((hit["model"] * L).sum() / L.sum()), 4)
        capture[f"n_units_{key}pct"] = int(np.ceil(pct * len(df)))
        den = boot @ y
        cap = (boot @ (hit["model"] * y)) / den
        diff = cap - (boot @ (hit["hotspot113"] * y)) / den
        capture[f"ci95_model_{key}pct"] = [round(float(v), 4) for v in np.percentile(cap, [2.5, 97.5])]
        capture[f"ci95_model_minus_hotspot113_{key}pct"] = [round(float(v), 4) for v in np.percentile(diff, [2.5, 97.5])]
    capture["disclaimer"] = (
        "Capture 不是分類準確率，而是「用某種排序取前 k%」能捕捉多少實際（114）傷亡事故。"
        "114 是答案 y，不能再當一條排序線（否則用答案評答案）。雙向道路只算一次；同分取期望值。"
    )
    (RISK / "capture.json").write_text(json.dumps(capture, ensure_ascii=False, indent=2), encoding="utf-8")

    sensitivity = {
        "at_10pct": {
            "EB_r": capture["Capture_model_10pct"], "hotspot_112": capture["Capture_hotspot112_10pct"],
            "hotspot_113": capture["Capture_hotspot113_10pct"], "pure_model": capture["Capture_pure_model_10pct"],
            "pure_history": capture["Capture_pure_history_10pct"], "random": capture["Capture_random_10pct_mean"],
        },
        "note": "比較 112／113 熱點、純環境基準、EB、四年歷史與隨機的 Capture@10%；皆以 114 為答案。",
    }
    (RISK / "sensitivity.json").write_text(json.dumps(sensitivity, ensure_ascii=False, indent=2), encoding="utf-8")
    coef_report = [
        {"feature": c, "label": FEATURE_LABEL.get(c, c), "coef_standardized": round(v, 4),
         "direction": "正相關" if v > 0 else "負相關", "approx_note": "由其他 21 區學得的標準化係數；相關非因果。"}
        for c, v in sorted(coef.items(), key=lambda x: -abs(x[1]))
    ]
    (RISK / "coefficients.json").write_text(
        json.dumps({"coefficients": coef_report, "night_plus_10pp": None, "metrics": metrics}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    k10 = int(np.ceil(0.10 * len(df)))
    df["rank_model"] = df["r"].rank(ascending=False)
    df["rank_hot"] = df["hotspot_113"].rank(ascending=False, method="min")  # 同分一律算熱點有入選，漏網才不會高估
    model_top = set(df.nlargest(k10, "r")["segment_id"])
    hot_top = set(df.loc[df["rank_hot"] <= k10, "segment_id"])
    df["in_model_top10"] = df["segment_id"].isin(model_top)
    df["in_hot_top10"] = df["segment_id"].isin(hot_top)

    # 漏網 3–5：熱點未進前10%、模型進、114>0
    miss_df = df[df["segment_id"].isin(model_top - hot_top) & (df["y_114"] > 0)].copy()
    mode = "classic_miss"
    if miss_df.empty:
        df["rank_gap"] = df["rank_hot"] - df["rank_model"]
        miss_df = df[df["y_114"] > 0].nlargest(5, "rank_gap")
        mode = "rank_gap_fallback"
        print("no classic miss; using rank-gap fallback")
    else:
        miss_df = miss_df.nlargest(min(5, len(miss_df)), "y_114")

    miss_rows = []
    for _, miss in miss_df.iterrows():
        miss_rows.append(
            {
                "segment_id": str(miss["segment_id"]),
                "name": str(miss.get("name", "")),
                "unit_type": str(miss.get("unit_type", "")),
                "y_114": int(miss["y_114"]),
                "y_113": int(miss["y_113"]),
                "eb": float(miss["eb"]),
                "rank_model": float(miss["rank_model"]),
                "rank_hot": float(miss["rank_hot"]),
                "pct_motorcycle": float(miss["pct_motorcycle"]),
                "pct_no_signal": float(miss["pct_no_signal"]),
                "pct_night": float(miss["pct_night"]),
                "near_school": int(miss.get("near_school", 0)),
            }
        )
    # 共同特徵
    common = {}
    if miss_rows:
        sub = pd.DataFrame(miss_rows)
        common = {
            "mean_pct_motorcycle": round(float(sub["pct_motorcycle"].mean()), 3),
            "mean_pct_no_signal": round(float(sub["pct_no_signal"].mean()), 3),
            "mean_pct_night": round(float(sub["pct_night"].mean()), 3),
            "share_near_school": round(float(sub["near_school"].mean()), 3),
            "interpretation": "漏網點共同傾向（相關非因果）",
        }
    missed_payload = {
        "mode": mode,
        "n": len(miss_rows),
        "cases": miss_rows,
        "primary": miss_rows[0] if miss_rows else {},
        "common_features": common,
        "rule": "先用 110–113 排序，再看 114；避免事後挑選偏差。",
    }
    # 兼容舊 UI：扁平 primary 欄位
    if miss_rows:
        missed_payload.update(miss_rows[0])
        missed_payload["segment_id"] = miss_rows[0]["segment_id"]
        missed_payload["name"] = miss_rows[0]["name"]
    (RISK / "missed_case.json").write_text(json.dumps(missed_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 誤報：模型前10% 但 114=0
    fp = df[df["in_model_top10"] & (df["y_114"] == 0)].nlargest(5, "r")
    fp_rows = fp[["segment_id", "name", "eb", "r", "y_train", "unit_type"]].to_dict(orient="records")
    (RISK / "false_positives.json").write_text(
        json.dumps(
            {
                "n_top10_with_y114_zero": int(((df["in_model_top10"]) & (df["y_114"] == 0)).sum()),
                "examples": fp_rows,
                "note": "模型高風險但 114 未發生；說明並非完美預測。",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    versions = {
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "random_state": RANDOM_STATE,
        "n_jobs": N_JOBS,
        "data_years": "110-114 ROC",
        "data_updated": "features from 110-113; label 114",
    }
    try:
        import lightgbm as lgb
        import sklearn

        versions["sklearn"] = sklearn.__version__
        versions["lightgbm"] = lgb.__version__
    except Exception:
        pass
    (RISK / "run_versions.json").write_text(json.dumps(versions, ensure_ascii=False, indent=2), encoding="utf-8")
    (RISK / "model_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")

    out = RISK / "risk_table.parquet"
    df.to_parquet(out, index=False)
    print(capture)
    print("missed primary:", missed_payload.get("segment_id"), "n=", missed_payload["n"])
    print("done α4")


if __name__ == "__main__":
    main()
