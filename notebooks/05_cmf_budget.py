"""β1：CMF 優先排序（僅參考）、預算清單、不建議／未入選、嚴重度。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pipeline.cmf_rules import city_excess_reasons, pick_treatment  # noqa: E402

RISK = ROOT / "risk"

def budget_list(cards: pd.DataFrame, budget: int, *, sort_col: str, max_items: int = 10_000):
    pool = cards[(cards["cost"] > 0) & (cards["delta"] > 0) & (cards["recommend"])].copy()
    pool = pool.sort_values(sort_col, ascending=False)
    chosen, spent, total_delta, total_sev = [], 0, 0.0, 0.0
    used = set()
    for _, r in pool.iterrows():
        if r["segment_id"] in used:
            continue
        if spent + r["cost"] > budget:
            continue
        chosen.append(
            {
                "segment_id": r["segment_id"],
                "name": r["name"],
                "treatment": r.get("treatment_short") or r["treatment"],
                "action_plan": r.get("action_plan") or r["treatment"],
                "delta": round(float(r["delta"]), 2),
                "delta_severity": round(float(r["delta_severity"]), 2),
                "cost": int(r["cost"]),
                "cost_level": r["cost_level"],
                "needs_field_survey": True,
            }
        )
        spent += int(r["cost"])
        total_delta += float(r["delta"])
        total_sev += float(r["delta_severity"])
        used.add(r["segment_id"])
        if len(chosen) >= max_items:
            break
    return chosen, total_delta, total_sev, used


def main() -> None:
    df = pd.read_parquet(RISK / "risk_table.parquet")
    city = {
        c: float(df[c].mean())
        for c in ["pct_night", "pct_pedestrian", "pct_motorcycle", "pct_no_signal", "pct_poor_sight"]
    }

    rows = []
    non_rec_examples = []
    for _, r in df.iterrows():
        treat = pick_treatment(r)
        reasons = city_excess_reasons(r, city)
        show_treat = treat["treatment"] if treat.get("recommend") or treat["reason"] == "件數<5" else treat["treatment"]
        row = {
            "segment_id": r["segment_id"],
            "name": r["name"] if pd.notna(r["name"]) else "",
            "unit_type": str(r.get("unit_type", "")),
            "y_114": int(r["y_114"]),
            "y_train": int(r["y_train"]),
            "eb": float(r["eb"]),
            "r": float(r["r"]),
            "mu_nb": float(r["mu_nb"]),
            "pct_above_city": round(100 * (float(r["r"]) / max(float(df["r"].mean()), 1e-9) - 1), 1),
            "reasons": reasons,
            "treatment": show_treat if int(r.get("sample_insufficient", 0)) == 0 else "樣本不足／不建議工項",
            "treatment_short": treat.get("treatment_short", show_treat)
            if int(r.get("sample_insufficient", 0)) == 0
            else "樣本不足／不建議工項",
            "action_plan": treat.get("action_plan", show_treat)
            if int(r.get("sample_insufficient", 0)) == 0
            else "件數偏少，建議先現場勘查，暫不提出具體施工項目。",
            "cmf": treat["cmf"] if int(r.get("sample_insufficient", 0)) == 0 else None,
            "cost": treat["cost"] if treat.get("recommend") else 0,
            "cost_level": treat.get("cost_level", "—"),
            "p": treat["p"],
            "delta": treat["delta"] if treat.get("recommend") else 0.0,
            "delta_severity": treat.get("delta_severity", 0.0) if treat.get("recommend") else 0.0,
            "mu_after": treat["mu_after"],
            "benefit_per_cost": treat.get("benefit_per_cost", 0),
            "recommend": bool(treat.get("recommend")),
            "needs_field_survey": True,
            "in_model_top10": bool(r["in_model_top10"]),
            "in_hot_top10": bool(r["in_hot_top10"]),
            "sample_insufficient": int(r.get("sample_insufficient", 0)),
            "length_m": float(r["length_m"]),
            "pct_pedestrian": float(r["pct_pedestrian"]),
            "pct_motorcycle": float(r["pct_motorcycle"]),
            "pct_car": float(r.get("pct_car", 0)),
            "pct_night": float(r["pct_night"]),
            "pct_no_signal": float(r["pct_no_signal"]),
            "pct_poor_sight": float(r["pct_poor_sight"]),
            "speed_median": float(r["speed_median"]),
            "ped_phase": int(r.get("ped_phase", 0)),
            "near_school": int(r.get("near_school", 0)),
            "cmf_disclaimer": "依國外 CMF 模擬，僅作優先排序參考；未經臺南施工前後校正，非保證少件。",
        }
        rows.append(row)
        # 不建議案例：高風險但未推薦工項（樣本不足或條件不符）
        if (not treat.get("recommend")) and float(r["r"]) >= float(df["r"].quantile(0.9)):
            non_rec_examples.append(
                {
                    "segment_id": row["segment_id"],
                    "name": row["name"],
                    "unit_type": row["unit_type"],
                    "r": row["r"],
                    "y_train": row["y_train"],
                    "pct_pedestrian": row["pct_pedestrian"],
                    "pct_no_signal": row["pct_no_signal"],
                    "treatment": row["treatment"],
                    "reason": treat.get("reason", ""),
                    "note": "高風險但不建議（樣本不足或型態條件不符）— 展示系統非無腦推薦",
                }
            )

    cards = pd.DataFrame(rows)
    cards.to_json(RISK / "segment_cards.json", orient="records", force_ascii=False, indent=2)

    risk = df.set_index("segment_id")
    cards["hot_score"] = cards["segment_id"].map(risk["hotspot_113"]).fillna(0)

    budgets = {}
    for b in (500, 1000, 2000):
        chosen, d_m, d_sev, used = budget_list(cards, b, sort_col="benefit_per_cost")
        _, d_h, _, _ = budget_list(cards, b, sort_col="hot_score")
        # 未入選但高風險
        leftover = cards[
            (~cards["segment_id"].isin(used))
            & (cards["in_model_top10"] | (cards["r"] >= cards["r"].quantile(0.95)))
            & (cards["sample_insufficient"] == 0)
        ].nlargest(15, "r")[
            ["segment_id", "name", "r", "eb", "y_114", "treatment", "recommend"]
        ]
        budgets[str(b)] = {
            "items": chosen[:10],
            "n_shown": min(10, len(chosen)),
            "n": len(chosen),
            "delta_model": round(d_m, 2),
            "delta_severity_model": round(d_sev, 2),
            "delta_hotspot_same_budget": round(d_h, 2),
            "not_selected_high_risk": leftover.to_dict(orient="records"),
            "disclaimer": "依國外 CMF 模擬預期約可減少之件數／嚴重度，尚未以臺南施工前後資料校正。",
            "note": "檔位 500/1000/2000 萬；成本為假設相對等級對應示意金額。",
        }

    (RISK / "budget_lists.json").write_text(json.dumps(budgets, ensure_ascii=False, indent=2), encoding="utf-8")
    (RISK / "non_recommend_examples.json").write_text(
        json.dumps(non_rec_examples[:10], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"cards {len(cards)} budgets keys={list(budgets)} non_rec={len(non_rec_examples)}")
    print("done β1")


if __name__ == "__main__":
    main()
