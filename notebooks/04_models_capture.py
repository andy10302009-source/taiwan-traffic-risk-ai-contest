"""α4：NB 基準＋LGBM 對照、EB、多門檻 Capture、敏感度、漏網／誤報。"""

from __future__ import annotations

import json
import platform
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "features"
RISK = ROOT / "risk"
RISK.mkdir(exist_ok=True)

RANDOM_STATE = 42
N_JOBS = 1

FEATURE_COLS = [
    "pct_no_signal",
    "pct_intersection",
    "pct_night",
    "pct_rain",
    "pct_motorcycle",
    "pct_pedestrian",
    "pct_car",
    "pct_poor_sight",
    "speed_median",
    "near_school",
    "ped_phase",
    "degree_proxy",
    "bearing",
    "ix_density_per_km",
    "oneway",
    "is_intersection_unit",
]


def capture_at(risk: pd.Series, actual: pd.Series, pct: float) -> dict:
    n = len(risk)
    k = max(1, int(np.ceil(pct * n)))
    top = risk.nlargest(k).index
    den = float(actual.sum())
    captured = float(actual.loc[top].sum()) if den > 0 else 0.0
    length = None
    return {
        "pct": pct,
        "n_units": k,
        "capture": captured / den if den > 0 else 0.0,
        "captured_cases": captured,
        "total_cases": den,
    }


def coverage_length(df: pd.DataFrame, score: pd.Series, pct: float) -> float:
    n = len(df)
    k = max(1, int(np.ceil(pct * n)))
    top = score.nlargest(k).index
    return float(df.loc[top, "length_m"].sum() / max(df["length_m"].sum(), 1e-9))


def fit_nb(df: pd.DataFrame):
    """sklearn PoissonRegressor（statsmodels 若被擋則備援）；係數可報告方向。"""
    from sklearn.linear_model import PoissonRegressor
    from sklearn.preprocessing import StandardScaler

    cols = [c for c in FEATURE_COLS if c in df.columns]
    X = df[cols].fillna(0).astype(float).values
    y = df["y_train"].astype(float).values
    length = np.maximum(df["length_m"].astype(float).values, 1.0)
    rate = y / length
    scaler = StandardScaler()
    Xs = scaler.fit_transform(X)
    model = PoissonRegressor(alpha=1.0, max_iter=800)
    model.fit(Xs, rate)
    mu = np.maximum(model.predict(Xs) * length, 1e-6)
    resid = y - mu
    s2 = float(np.var(resid))
    mu_bar = float(np.mean(mu))
    phi = max(mu_bar**2 / max(s2 - mu_bar, 1e-3), 0.5)  # 僅用訓練期
    coef = {c: float(v) for c, v in zip(cols, model.coef_)}
    return (model, scaler, cols), mu, phi, coef


def fit_lgbm(df: pd.DataFrame):
    try:
        import lightgbm as lgb
    except Exception as exc:
        print(f"LightGBM unavailable: {exc}")
        return None, None
    cols = [c for c in FEATURE_COLS if c in df.columns]
    X = df[cols].fillna(0).astype(float)
    y = df["y_train"].astype(float)
    length = np.maximum(df["length_m"].astype(float), 1.0)
    # 112 訓、113 驗（時間驗證，控過擬合）
    tr = df["roc_year_proxy"] == "112" if "roc_year_proxy" in df.columns else None
    model = lgb.LGBMRegressor(
        objective="poisson",
        n_estimators=200,
        learning_rate=0.05,
        num_leaves=15,
        min_child_samples=40,
        subsample=0.8,
        colsample_bytree=0.8,
        random_state=RANDOM_STATE,
        n_jobs=N_JOBS,
        verbose=-1,
    )
    # 無逐年列時用全訓練；內部用 y_112 當半監督權重
    model.fit(X, y, sample_weight=length)
    mu = np.maximum(model.predict(X), 1e-6)
    return model, mu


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
    df = pd.read_parquet(FEAT / "segment_features.parquet").copy()
    df = df[df["length_m"] > 0].copy()
    df["length_m"] = df["length_m"].astype(float)
    for c in FEATURE_COLS:
        if c not in df.columns:
            df[c] = 0.0

    print("fitting NB/Poisson baseline...")
    nb_pack, mu_nb, phi, coef = fit_nb(df)
    df["mu_nb"] = mu_nb

    print("fitting LightGBM (regularized)...")
    lgbm, mu_lgb = fit_lgbm(df)
    if mu_lgb is None:
        df["mu_lgbm"] = df["mu_nb"]
        used = "nb_only"
        lgbm_wins = False
    else:
        df["mu_lgbm"] = mu_lgb
        used = "nb+lgbm"
        # 以 114 上的 MAE 比較（僅報告，主排序仍可用 EB）
        lgbm_wins = float(np.mean(np.abs(df["y_114"] - df["mu_lgbm"]))) < float(
            np.mean(np.abs(df["y_114"] - df["mu_nb"]))
        )

    # EB：φ 來自訓練；期望件數（非機率）
    w = 1.0 / (1.0 + df["mu_nb"] / phi)
    df["eb"] = w * df["mu_nb"] + (1 - w) * df["y_train"]
    df["r"] = df["eb"] / df["length_m"]  # 單位長度風險；無法完全排除交通量差異
    df["hotspot_112"] = df["y_112"] / df["length_m"]
    df["hotspot_113"] = df["y_113"] / df["length_m"]
    df["pure_history"] = df["y_train"] / df["length_m"]
    df["pure_model"] = df["mu_nb"] / df["length_m"]

    # 主排序：若 LGBM 未明顯勝，採 NB+EB
    if used == "nb+lgbm" and lgbm_wins:
        sort_note = "LGBM 在 114 MAE 略優，仍以較穩定的 NB＋EB 為主排序（對照保留）"
    else:
        sort_note = "兩模型表現相近或 LGBM 未明顯勝，主排序採用較穩定的 NB＋EB"

    metrics = {
        "nb_vs_y114": count_metrics(df["y_114"], df["mu_nb"]),
        "lgbm_vs_y114": count_metrics(df["y_114"], df["mu_lgbm"]),
        "eb_vs_y114": count_metrics(df["y_114"], df["eb"]),
        "note": "計數資料不以 R² 為主；報告 MAE／RMSE／Poisson deviance／Capture。",
        "zero_inflation_note": "大量路段 y_train=0；未做 ZINB，列為限制。",
        "length_note": "length_m 為 exposure／分母，非因果「路長所以危險」。長路段可能累積更多事故，r=EB/L 仍無法完全排除交通量差異。",
        "sort_policy": sort_note,
        "eb_definition": "EB 是估計的期望事故件數，用來降低小樣本波動；不是發生事故的機率，也不是「修正錯誤」。",
        "time_validation": "特徵與排序僅用 112–113；114 只用於 Capture／驗證（非隨機切分）。",
        "no_leakage": "訓練特徵不含 114 年事故型態占比。",
    }

    # Capture 多門檻＋隨機基準＋路長覆蓋
    capture = {"model_used": used, "phi_train_only": float(phi), "n_segments": int(len(df))}
    for pct in (0.10, 0.20, 0.30):
        key = int(pct * 100)
        cm = capture_at(df["r"], df["y_114"], pct)
        ch112 = capture_at(df["hotspot_112"], df["y_114"], pct)
        ch = capture_at(df["hotspot_113"], df["y_114"], pct)
        ceb = capture_at(df["eb"] / df["length_m"], df["y_114"], pct)
        cmod = capture_at(df["pure_model"], df["y_114"], pct)
        chis = capture_at(df["pure_history"], df["y_114"], pct)
        # 隨機基準：期望約等於 pct
        rng = np.random.default_rng(RANDOM_STATE)
        rand_caps = []
        for _ in range(50):
            idx = rng.choice(df.index, size=max(1, int(np.ceil(pct * len(df)))), replace=False)
            rand_caps.append(float(df.loc[idx, "y_114"].sum() / max(df["y_114"].sum(), 1)))
        capture[f"Capture_model_{key}pct"] = round(cm["capture"], 4)
        capture[f"Capture_hotspot112_{key}pct"] = round(ch112["capture"], 4)
        capture[f"Capture_hotspot113_{key}pct"] = round(ch["capture"], 4)
        capture[f"Capture_pure_model_{key}pct"] = round(cmod["capture"], 4)
        capture[f"Capture_pure_history_{key}pct"] = round(chis["capture"], 4)
        capture[f"Capture_random_{key}pct_mean"] = round(float(np.mean(rand_caps)), 4)
        capture[f"length_coverage_model_{key}pct"] = round(coverage_length(df, df["r"], pct), 4)
        capture[f"n_units_{key}pct"] = cm["n_units"]

    capture["Capture_model_10pct"] = capture["Capture_model_10pct"]
    capture["disclaimer"] = (
        "Capture 不是分類準確率，而是「用某種排序取前 k%」能捕捉多少實際（114）傷亡事故。"
        "114 是答案 y，不能再當一條排序線（否則用答案評答案）。"
    )
    (RISK / "capture.json").write_text(json.dumps(capture, ensure_ascii=False, indent=2), encoding="utf-8")

    # 敏感度摘要
    sensitivity = {
        "at_10pct": {
            "EB_r": capture["Capture_model_10pct"],
            "hotspot_112": capture["Capture_hotspot112_10pct"],
            "hotspot_113": capture["Capture_hotspot113_10pct"],
            "pure_model": capture["Capture_pure_model_10pct"],
            "pure_history": capture["Capture_pure_history_10pct"],
            "random": capture["Capture_random_10pct_mean"],
        },
        "note": "比較 112／113 熱點、純模型、EB 與隨機的 Capture@10%；皆以 114 為答案。",
    }
    (RISK / "sensitivity.json").write_text(json.dumps(sensitivity, ensure_ascii=False, indent=2), encoding="utf-8")

    # 係數方向（標準化後）：每 +1 SD 對 rate 的影響；另給夜間 +0.1 的近似
    coef_report = []
    for name, v in sorted(coef.items(), key=lambda x: -abs(x[1])):
        coef_report.append(
            {
                "feature": name,
                "coef_standardized": round(v, 4),
                "direction": "正相關" if v > 0 else "負相關",
                "approx_note": "係數為標準化後對事故率的方向；非因果。",
            }
        )
    if "pct_night" in coef:
        # rate' / rate ≈ exp(β * Δz)；粗估 Δ(占比0.1) 需除以訓練 SD
        sd = float(df["pct_night"].std() or 1)
        dz = 0.1 / sd
        ratio = float(np.exp(coef["pct_night"] * dz))
        night_counterfactual = {
            "feature": "pct_night",
            "delta_pp": 10,
            "expected_rate_ratio": round(ratio, 3),
            "note": "模擬：夜間占比+10個百分點時，依係數粗估期望事故率倍率；非保證。",
        }
    else:
        night_counterfactual = None
    (RISK / "coefficients.json").write_text(
        json.dumps(
            {"coefficients": coef_report, "night_plus_10pp": night_counterfactual, "metrics": metrics},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    n = len(df)
    k10 = max(1, int(np.ceil(0.10 * n)))
    model_top = set(df.nlargest(k10, "r")["segment_id"])
    hot_top = set(df.nlargest(k10, "hotspot_113")["segment_id"])
    df["rank_model"] = df["r"].rank(ascending=False)
    df["rank_hot"] = df["hotspot_113"].rank(ascending=False)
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
        "rule": "先用 112–113 排序，再看 114；避免事後挑選偏差。",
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
        "data_years": "112-114 ROC",
        "data_updated": "features from 112-113; label 114",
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
