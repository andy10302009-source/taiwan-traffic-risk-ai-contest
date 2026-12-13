"""快速驗證關鍵產出與不變量。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
errors: list[str] = []


def ok(cond: bool, msg: str) -> None:
    if not cond:
        errors.append(msg)
    else:
        print("OK", msg)


def main() -> int:
    dedup = json.loads((ROOT / "clean" / "dedup_meta.json").read_text(encoding="utf-8"))
    ok(dedup["n_tainan_raw_rows"] > dedup["n_dedup_cases"], "dedup before>after")

    snap = json.loads((ROOT / "features" / "snap_meta.json").read_text(encoding="utf-8"))
    ok(snap.get("snap_rate", 0) >= 0.85, f"snap_rate>={snap.get('snap_rate')}")
    ok("n_unsnapped_within_or_beyond_30m" in snap, "unsnapped count")
    ok(snap.get("n_intersections", 0) > 0, "intersection units")

    cap = json.loads((ROOT / "risk" / "capture.json").read_text(encoding="utf-8"))
    for k in ("Capture_model_10pct", "Capture_model_20pct", "Capture_model_30pct", "Capture_random_10pct_mean"):
        ok(k in cap, k)

    missed = json.loads((ROOT / "risk" / "missed_case.json").read_text(encoding="utf-8"))
    ok(missed.get("n", 0) >= 1, f"missed n={missed.get('n')}")
    ok(bool(missed.get("segment_id")), f"missed={missed.get('segment_id')}")

    cards = pd.read_json(ROOT / "risk" / "segment_cards.json")
    ok(len(cards) > 1000, f"cards={len(cards)}")
    ok("pct_car" in cards.columns, "pct_car in cards")

    budgets = json.loads((ROOT / "risk" / "budget_lists.json").read_text(encoding="utf-8"))
    ok(budgets["2000"]["delta_model"] >= budgets["500"]["delta_model"], "budget monotone")
    ok("not_selected_high_risk" in budgets["1000"], "not_selected list")

    feat = pd.read_parquet(ROOT / "features" / "segment_features.parquet")
    ok("is_intersection_unit" in feat.columns or "unit_type" in feat.columns, "unit type")
    ok("ix_density_per_km" in feat.columns, "ix density")

    for p in (
        ROOT / "risk" / "sensitivity.json",
        ROOT / "risk" / "false_positives.json",
        ROOT / "risk" / "coefficients.json",
        ROOT / "risk" / "model_metrics.json",
        ROOT / "docs" / "snap_report.md",
        ROOT / "submit" / "demo_map.html",
        ROOT / "app" / "page_analysis.py",
        ROOT / "app" / "page_traffic_demo.py",
        ROOT / "app" / "page_vision_alert.py",
        ROOT / "alerts" / "log.json",
        ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.mp4",
        ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.json",
    ):
        ok(p.exists(), str(p.relative_to(ROOT)))

    a1 = (ROOT / "app" / "page_analysis.py").read_text(encoding="utf-8")
    a2 = (ROOT / "app" / "page_traffic_demo.py").read_text(encoding="utf-8")
    ok("render_algo_sidebar" in a1, "algo sidebar on page1")
    ok("112 年件數（真實）" in a1 and "layer_value_col" in a1, "112/113 layer options on page1")
    ok("action_plan" in a1, "concrete action plan on page1")
    cards = __import__("json").loads((ROOT / "risk" / "segment_cards.json").read_text(encoding="utf-8"))
    ok(any(c.get("action_plan", "").startswith("計畫") for c in cards[:500]), "action_plan field in cards")
    ok("render_backtest_sidebar" in a2, "backtest sidebar on page2")
    ok("render_backtest_proof" in a2, "backtest proof charts on page2")
    ok("cong_before" in a2, "congestion flow on page2")
    ok("accident_dot_map" in (ROOT / "app" / "common.py").read_text(encoding="utf-8"), "shared accident_dot_map")
    ok((ROOT / "web" / "server.py").exists(), "FastAPI server")
    ok((ROOT / "static" / "index.html").exists(), "static index.html")
    ok((ROOT / "static" / "traffic.html").exists(), "static traffic.html")
    ok((ROOT / "static" / "vision.html").exists(), "static vision.html")

    if errors:
        print("FAIL")
        for e in errors:
            print(" -", e)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
