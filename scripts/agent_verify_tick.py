"""檢驗一市版套＋AI 助手＋專案匯入 API 是否落地。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web.agent import chat, explain_segment, suggest_treatment
from web.cities import get_active_city, list_cities, set_active_city
from web.data_loader import clear_bundle_cache, load_bundle, missed_public
from web import projects as user_projects


def main():
    gaps = []
    cities = list_cities()
    if cities.get("max_active") != 1:
        gaps.append("max_active!=1")
    if len(cities.get("cities") or []) < 20:
        gaps.append("registry missing full Taiwan cities")
    if not any(c["id"] == "tainan" and c["ready"] for c in cities["cities"]):
        gaps.append("tainan not ready")
    try:
        set_active_city("kaohsiung")
        gaps.append("kaohsiung should reject")
    except ValueError:
        pass
    set_active_city("tainan")
    clear_bundle_cache()
    load_bundle.cache_clear()
    b = load_bundle()
    if b["df"].empty:
        gaps.append("empty bundle")

    mid = missed_public().get("segment_id") or "S003471"
    ex = explain_segment(mid)
    if not ex.get("facts"):
        gaps.append("explain_segment missing facts")
    sug = suggest_treatment(mid)
    if "改善" not in sug.get("reply", "") and "建議" not in sug.get("reply", "") and "勘查" not in sug.get("reply", ""):
        gaps.append("suggest_treatment weak reply")

    r = chat("解釋此地", selected_segment_id=mid)
    if not r.get("reply"):
        gaps.append("chat explain empty")
    r2 = chat("建議改善", selected_segment_id=mid)
    types = {a.get("type") for a in r2.get("ui_actions") or []}
    if "focus_segment" not in types:
        gaps.append("suggest missing focus action")
    r3 = chat("本頁在做什麼", page="/")
    if "版面①" not in r3.get("reply", "") and "①" not in r3.get("reply", ""):
        gaps.append("page help weak")

    # projects API surface
    try:
        user_projects.ensure_root()
        listed = user_projects.list_projects()
        if "projects" not in listed:
            gaps.append("projects list missing")
        # create + delete smoke project
        man = user_projects.create_project("verify_tmp", type_="import_overlay")
        pid = man["id"]
        sample = "date,lat,lon,type,note,year\n20240101,23.03,120.25,A2,verify,113\n".encode("utf-8")
        imp = user_projects.import_file(pid, "accidents", sample, "t.csv")
        if imp.get("added", 0) < 1:
            gaps.append("import accidents failed")
        ov = user_projects.enabled_overlay_points(pid)
        if not ov.get("accidents"):
            gaps.append("overlay empty after import")
        user_projects.delete_project(pid)
    except Exception as e:
        gaps.append(f"projects smoke: {e}")

    for rel in (
        "static/js/agent.js",
        "cities/registry.json",
        "web/agent.py",
        "web/cities.py",
        "web/projects.py",
        "web/jobs.py",
        "pipeline/city_run.py",
        "user_projects/.gitkeep",
    ):
        if not (ROOT / rel).exists():
            gaps.append(f"missing {rel}")

    idx = (ROOT / "static/index.html").read_text(encoding="utf-8")
    if "agent.js" not in idx:
        gaps.append("index missing agent.js")

    out = {
        "ok": not gaps,
        "city": get_active_city().get("label"),
        "missed": mid,
        "gaps": gaps,
        "explain_preview": (ex.get("reply") or "")[:120],
        "n_cities": len(cities.get("cities") or []),
    }
    print("AGENT_VERIFY", json.dumps(out, ensure_ascii=False))
    return 0 if not gaps else 1


if __name__ == "__main__":
    raise SystemExit(main())
