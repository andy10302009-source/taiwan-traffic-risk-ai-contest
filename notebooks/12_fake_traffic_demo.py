"""版面 2 輔助：預先寫入假車流 demo 摘要（App 也可即時算）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RISK = ROOT / "risk"


def main():
    cards = pd.read_json(RISK / "segment_cards.json")
    budgets = json.loads((RISK / "budget_lists.json").read_text(encoding="utf-8"))
    items = budgets.get("1000", {}).get("items", [])
    ids = [x["segment_id"] for x in items]
    sub = cards[cards["segment_id"].isin(ids)]
    delta = float(sub["delta"].sum()) if len(sub) else 0.0
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "budget_tier": 1000,
        "selected": ids,
        "delta_sim_total": round(delta, 3),
        "note": "預設 1000 萬方案；App 可手動改選。假車流非實測。",
    }
    (RISK / "fake_traffic_demo.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("wrote", RISK / "fake_traffic_demo.json")


if __name__ == "__main__":
    main()
