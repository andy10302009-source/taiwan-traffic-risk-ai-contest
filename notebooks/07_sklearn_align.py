"""γ1：以路段超額型態為弱標籤，RF／Logistic 對齊影像／事故型態。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score
from sklearn.model_selection import cross_val_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

ROOT = Path(__file__).resolve().parents[1]
FEAT = ROOT / "features"
RISK = ROOT / "risk"
OUT_JSON = RISK / "sklearn_align.json"
OUT_CSV = FEAT / "type_align_predictions.csv"


def weak_label(row: pd.Series) -> str:
    scores = {
        "行人型": float(row["pct_pedestrian"]),
        "機車型": float(row["pct_motorcycle"]),
        "車流衝突型": float(row["pct_car"]) * 0.6 + float(row["pct_intersection"]) * 0.4,
    }
    return max(scores, key=scores.get)


def main():
    feat = pd.read_parquet(FEAT / "segment_features.parquet")
    risk = pd.read_parquet(RISK / "risk_table.parquet")
    df = feat.merge(risk[["segment_id", "eb", "r", "y_114"]], on="segment_id", how="inner")
    # 僅用樣本足夠者當訓練弱標籤
    df = df[df["y_train"] >= 5].copy()
    df["label"] = df.apply(weak_label, axis=1)

    X_cols = [
        "pct_pedestrian",
        "pct_motorcycle",
        "pct_car",
        "pct_intersection",
        "pct_no_signal",
        "pct_night",
        "pct_rain",
        "speed_median",
        "ped_phase",
        "length_m",
    ]
    for c in X_cols:
        if c not in df.columns:
            df[c] = 0.0
    X = df[X_cols].fillna(0.0)
    y = df["label"]

    rf = RandomForestClassifier(n_estimators=200, random_state=42, class_weight="balanced")
    lr = Pipeline(
        [
            ("sc", StandardScaler()),
            ("clf", LogisticRegression(max_iter=1000, class_weight="balanced")),
        ]
    )
    rf_cv = float(np.mean(cross_val_score(rf, X, y, cv=5, scoring="accuracy")))
    lr_cv = float(np.mean(cross_val_score(lr, X, y, cv=5, scoring="accuracy")))

    rf.fit(X, y)
    pred = rf.predict(X)
    train_acc = float(accuracy_score(y, pred))

    out = df[["segment_id", "name"]].copy() if "name" in df.columns else df[["segment_id"]].copy()
    out["weak_label"] = y.values
    out["pred_rf"] = pred
    out["agree"] = out["weak_label"] == out["pred_rf"]
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")

    # 若有 YOLO 輸出，對示範路段比對「影像占比最高類」與弱標籤
    video_align = None
    vf = FEAT / "video_features.csv"
    if vf.exists():
        v = pd.read_csv(vf)
        merged = v.merge(out[["segment_id", "weak_label"]], on="segment_id", how="left")

        def img_type(r):
            m = {
                "行人型": r.get("share_person", 0),
                "機車型": r.get("share_motorcycle", 0),
                "車流衝突型": r.get("share_car", 0),
            }
            return max(m, key=m.get)

        merged["img_type"] = merged.apply(img_type, axis=1)
        ok = merged.dropna(subset=["weak_label"])
        video_align = {
            "n": int(len(ok)),
            "agree_rate": float((ok["img_type"] == ok["weak_label"]).mean()) if len(ok) else None,
            "rows": ok[["segment_id", "weak_label", "img_type"]].to_dict(orient="records"),
        }

    payload = {
        "rf_cv_accuracy": round(rf_cv, 3),
        "logistic_cv_accuracy": round(lr_cv, 3),
        "rf_train_accuracy": round(train_acc, 3),
        "n_train": int(len(df)),
        "label_counts": y.value_counts().to_dict(),
        "video_align": video_align,
        "disclaimer": "弱標籤來自事故超額型態，不宣稱取代件數預測；影像對讀僅加值解釋。",
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
