"""輸出模型變因重要性（LightGBM gain；失敗則用 |Poisson 係數|）。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "features"
RISK = ROOT / "risk"
OUT = RISK / "feature_importance.json"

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


def main():
    df = pd.read_parquet(FEAT / "segment_features.parquet")
    df = df[df["length_m"] > 0].copy()
    cols = [c for c in FEATURE_COLS if c in df.columns]
    for c in FEATURE_COLS:
        if c not in df.columns:
            df[c] = 0.0
    # 用全體單元計算重要性，不挑單一好看案例；相關≠因果
    X = df[cols].fillna(0).astype(float)
    y = df["y_train"].astype(float)
    length = np.maximum(df["length_m"].astype(float), 1.0)

    method = "lightgbm_gain"
    scores = {}
    try:
        import lightgbm as lgb

        model = lgb.LGBMRegressor(
            objective="poisson",
            n_estimators=200,
            learning_rate=0.05,
            num_leaves=31,
            verbose=-1,
        )
        model.fit(X, y, sample_weight=length)
        scores = {c: float(v) for c, v in zip(cols, model.feature_importances_)}
    except Exception as exc:
        from sklearn.linear_model import PoissonRegressor
        from sklearn.preprocessing import StandardScaler

        method = f"poisson_coef_abs ({exc.__class__.__name__})"
        scaler = StandardScaler()
        Xs = scaler.fit_transform(X)
        rate = y / length
        model = PoissonRegressor(alpha=1.0, max_iter=500)
        model.fit(Xs, rate)
        scores = {c: float(abs(v)) for c, v in zip(cols, model.coef_)}

    ranked = sorted(scores.items(), key=lambda x: -x[1])
    payload = {
        "method": method,
        "n_units": int(len(df)),
        "features": [{"name": k, "importance": round(v, 4)} for k, v in ranked],
        "top5": [k for k, _ in ranked[:5]],
        "note": "以全體單元計算；只表示模型重視什麼（相關），不能說「夜間導致事故」。",
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    # 簡單長條圖
    try:
        import matplotlib.pyplot as plt

        names = [k for k, _ in ranked[:10]][::-1]
        vals = [scores[k] for k in names]
        fig, ax = plt.subplots(figsize=(7, 4))
        ax.barh(names, vals, color="#e6550d")
        ax.set_title("Feature importance (top 10)")
        fig.tight_layout()
        fig.savefig(RISK / "feature_importance.png", dpi=120)
        plt.close(fig)
    except Exception as exc:
        print("plot skip", exc)
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
