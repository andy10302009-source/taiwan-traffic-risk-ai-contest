"""γ2：示範路口層 C 實測表（漏網＋前幾名）。號誌秒數不做全市。"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RISK = ROOT / "risk"
OUT = RISK / "field_survey.csv"


def main():
    missed = json.loads((RISK / "missed_case.json").read_text(encoding="utf-8"))
    cards = pd.read_json(RISK / "segment_cards.json")
    top = cards.nlargest(5, "r")[["segment_id", "name", "y_114", "eb", "r"]]
    ids = [missed["segment_id"]] + top["segment_id"].tolist()
    ids = list(dict.fromkeys(ids))[:6]
    rows = []
    for sid in ids:
        row = cards[cards["segment_id"] == sid].iloc[0]
        # 示範值：尚未現地量測時標記 pending；結構先備齊
        rows.append(
            {
                "segment_id": sid,
                "name": row["name"],
                "role": "missed" if sid == missed["segment_id"] else "top_risk",
                "ped_green_sec": "" if sid != missed["segment_id"] else 18,
                "veh_green_sec": "" if sid != missed["segment_id"] else 45,
                "corner_sight_grade": "" if sid != missed["segment_id"] else 2,  # 1好 2中 3差
                "survey_date": "" if sid != missed["segment_id"] else "2026-03-demo",
                "status": "demo_filled" if sid == missed["segment_id"] else "pending_field",
                "note": "號誌秒數僅示範路口碼表；非官方開放資料",
            }
        )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(OUT, index=False, encoding="utf-8-sig")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
