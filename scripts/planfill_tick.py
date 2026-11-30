"""planfill loop 實際執行：檢查缺口、補可自動項、跑 smoke。勿改 plan 檔。"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "risk" / "planfill_status.json"


def _exists(rel: str) -> bool:
    return (ROOT / rel).exists()


def ensure_alerts() -> None:
    p = ROOT / "alerts" / "log.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text("[]", encoding="utf-8")


def ensure_vision_demo() -> str:
    vid = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.mp4"
    meta = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.json"
    if vid.exists() and meta.exists() and vid.stat().st_size > 100_000:
        return "ok_existing"
    script = ROOT / "notebooks" / "13_make_vision_demo_video.py"
    if not script.exists():
        return "missing_script"
    r = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    return "regenerated" if r.returncode == 0 else f"fail:{r.returncode}"


def ensure_static_map() -> str:
    html = ROOT / "submit" / "demo_map.html"
    if html.exists() and html.stat().st_size > 50_000:
        return "ok_existing"
    script = ROOT / "notebooks" / "11_export_static_map.py"
    if not script.exists():
        return "missing_script"
    r = subprocess.run(
        [sys.executable, str(script)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=300,
    )
    return "regenerated" if r.returncode == 0 else f"fail:{r.returncode}"


def check_code_markers() -> dict:
    a1 = (ROOT / "app" / "page_analysis.py").read_text(encoding="utf-8")
    a2 = (ROOT / "app" / "page_traffic_demo.py").read_text(encoding="utf-8")
    a3 = (ROOT / "app" / "page_vision_alert.py").read_text(encoding="utf-8")
    return {
        "algo_sidebar": "render_algo_sidebar" in a1,
        "backtest_sidebar": "render_backtest_sidebar" in a2,
        "cong_wind": "cong_before" in a2 and "風向" in a2,
        "vision_video": "yongkang_risk_sim" in a3,
        "export_csv": "匯出改善清單 CSV" in a1,
    }


def inventory() -> dict:
    keys = {
        "dedup_meta": "clean/dedup_meta.json",
        "quality_report": "docs/quality_report.md",
        "snap_meta": "features/snap_meta.json",
        "snap_report": "docs/snap_report.md",
        "capture": "risk/capture.json",
        "sensitivity": "risk/sensitivity.json",
        "missed": "risk/missed_case.json",
        "false_pos": "risk/false_positives.json",
        "cards": "risk/segment_cards.json",
        "budget": "risk/budget_lists.json",
        "demo_map": "submit/demo_map.html",
        "vision_mp4": "raw/vision_demo/yongkang_risk_sim.mp4",
        "vision_meta": "raw/vision_demo/yongkang_risk_sim.json",
        "manual_說明書": "docs/作品說明書草稿.md",
        "manual_來源表": "docs/來源表.md",
        "manual_影片腳本": "docs/影片腳本_2分30秒.md",
    }
    present = {k: _exists(v) for k, v in keys.items()}
    # 人工項
    manual_pending = []
    submit = ROOT / "submit"
    has_video = any(submit.glob("*.mp4")) or any(submit.glob("*.mov"))
    has_affidavit = any(submit.glob("*切結*")) or any(submit.glob("*affidavit*")) or any(
        submit.glob("*.pdf")
    )
    if not has_video:
        manual_pending.append("submit/ 操作成片（2–3分，需人工錄製）")
    if not has_affidavit:
        manual_pending.append("submit/ 切結書掃描（需人工）")
    # 真實街景：若仍是 demo 檔名則標記
    sv = ROOT / "raw" / "streetview"
    if sv.exists() and not any(sv.glob("*yongkang*")) and not any(sv.glob("*永康*")):
        manual_pending.append("raw/streetview 永康實景替換後重跑 06（可選）")
    return {"artifacts": present, "manual_pending": manual_pending}


def run_smoke() -> dict:
    r = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "smoke_test.py")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    return {
        "returncode": r.returncode,
        "tail": (r.stdout or "" + r.stderr or "")[-800:],
        "pass": r.returncode == 0,
    }


def main() -> int:
    ensure_alerts()
    actions = {
        "vision_demo": ensure_vision_demo(),
        "static_map": ensure_static_map(),
    }
    inv = inventory()
    markers = check_code_markers()
    smoke = run_smoke()
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "actions": actions,
        "code_markers": markers,
        "inventory": inv,
        "smoke": {"pass": smoke["pass"], "returncode": smoke["returncode"]},
        "note": "可自動項已嘗試補齊；成片／切結／實景街景需人工",
    }
    STATUS.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PLANFILL_TICK", json.dumps({"smoke": smoke["pass"], "manual": inv["manual_pending"], "actions": actions}, ensure_ascii=False))
    if not smoke["pass"]:
        print(smoke["tail"])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
