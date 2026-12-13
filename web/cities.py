"""一市一包：同時最多啟用一個縣市資料包；作用中專案 pack 可覆寫路徑。"""

from __future__ import annotations

import json
from pathlib import Path

from web import visitor

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "cities" / "registry.json"
ACTIVE_CITY_FILE = ROOT / "user_projects" / "_active_city.json"

_ACTIVE_CITY_ID: str | None = None


def _load_registry() -> dict:
    if not REGISTRY_PATH.exists():
        return {
            "max_active": 1,
            "default_city": "tainan",
            "cities": [
                {
                    "id": "tainan",
                    "label": "臺南市",
                    "ready": True,
                    "focus_label": "永康區（示範範圍）",
                    "data_root": ".",
                    "bounds": [[22.985, 120.205], [23.075, 120.295]],
                    "center": [23.03, 120.25],
                }
            ],
        }
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _persist_active(city_id: str, district: str | None = None) -> None:
    ACTIVE_CITY_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload: dict = {"city_id": city_id}
    dist = (district or "").strip()
    if dist:
        payload["district"] = dist
    ACTIVE_CITY_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _restore_active_payload() -> dict:
    mine = visitor.selection()
    if mine and mine.get("city_id"):
        return mine
    if ACTIVE_CITY_FILE.exists():
        try:
            data = json.loads(ACTIVE_CITY_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def _restore_active() -> str | None:
    return _restore_active_payload().get("city_id")


def _restore_district() -> str | None:
    dist = str(_restore_active_payload().get("district") or "").strip()
    return dist or None


def list_cities() -> dict:
    reg = _load_registry()
    active = get_active_city()
    cities = []
    for c in reg.get("cities", []):
        cities.append(
            {
                "id": c["id"],
                "label": c.get("label") or c["id"],
                "ready": bool(c.get("ready")),
                "focus_label": c.get("focus_label") or "",
                "note": c.get("note") or "",
                "active": c["id"] == active["id"],
                "center": c.get("center"),
                "bounds": c.get("bounds"),
            }
        )
    return {
        "max_active": int(reg.get("max_active") or 1),
        "active": active,
        "cities": cities,
    }


def get_city_by_id(city_id: str) -> dict | None:
    reg = _load_registry()
    for c in reg.get("cities", []):
        if c.get("id") == city_id:
            return c
    return None


def get_active_city() -> dict:
    global _ACTIVE_CITY_ID
    reg = _load_registry()
    default_id = reg.get("default_city") or "tainan"
    if visitor.state() is not None:
        cid = _restore_active() or default_id
    else:
        if _ACTIVE_CITY_ID is None:
            _ACTIVE_CITY_ID = _restore_active() or default_id
        cid = _ACTIVE_CITY_ID or default_id
    city = get_city_by_id(cid) or get_city_by_id(default_id) or (reg.get("cities") or [{}])[0]

    # 作用中專案若就緒且縣市一致：覆寫中心／範圍／行政區標籤
    overlay = {}
    try:
        from web.projects import get_active_project

        proj = get_active_project()
        if proj and proj.get("pack_ready"):
            proj_cid = str(proj.get("city_id") or "")
            if proj_cid and proj_cid == str(city.get("id") or ""):
                if proj.get("center"):
                    overlay["center"] = proj["center"]
                if proj.get("bounds"):
                    overlay["bounds"] = proj["bounds"]
                if proj.get("focus_label"):
                    overlay["focus_label"] = proj["focus_label"]
                elif proj.get("district"):
                    overlay["focus_label"] = f"{city.get('label')}／{proj.get('district')}"
                overlay["from_project"] = proj.get("id")
                overlay["district"] = proj.get("district") or ""
            elif proj_cid and proj_cid != str(city.get("id") or ""):
                # 專案縣市與目前選擇不一致時，改以專案縣市為準（切專案驅動）
                proj_city = get_city_by_id(proj_cid)
                if proj_city:
                    city = proj_city
                if proj.get("center"):
                    overlay["center"] = proj["center"]
                if proj.get("bounds"):
                    overlay["bounds"] = proj["bounds"]
                if proj.get("focus_label"):
                    overlay["focus_label"] = proj["focus_label"]
                elif proj.get("district"):
                    overlay["focus_label"] = f"{city.get('label')}／{proj.get('district')}"
                overlay["from_project"] = proj.get("id")
                overlay["district"] = proj.get("district") or ""
    except Exception:
        pass

    # 無專案時：用使用者選的行政區；臺南預設永康區
    saved_district = _restore_district() or ""
    if not overlay.get("district"):
        if saved_district:
            overlay["district"] = saved_district
        elif str(city.get("id") or "") == "tainan":
            overlay["district"] = "永康區"
        if overlay.get("district") and not overlay.get("focus_label"):
            if str(city.get("id") or "") == "tainan" and overlay["district"] == "永康區":
                overlay["focus_label"] = "永康區（預設）"
            else:
                overlay["focus_label"] = f"{city.get('label')}／{overlay['district']}"

    return {
        "id": city.get("id"),
        "label": city.get("label"),
        "ready": bool(city.get("ready")),
        "focus_label": overlay.get("focus_label") or city.get("focus_label") or "",
        "district": overlay.get("district") or "",
        "note": city.get("note") or "",
        "data_root": city.get("data_root") or ".",
        "bounds": overlay.get("bounds") or city.get("bounds") or [[22.985, 120.205], [23.075, 120.295]],
        "center": overlay.get("center") or city.get("center") or [23.03, 120.25],
        "max_active": int(reg.get("max_active") or 1),
        "from_project": overlay.get("from_project"),
    }


def set_active_city(
    city_id: str, *, allow_unready: bool = False, district: str | None = None
) -> dict:
    """切換目前分析縣市（硬限制一次一市）。未就緒預設拒絕（除非 allow_unready 僅供 UI 記住選項）。"""
    global _ACTIVE_CITY_ID
    city = get_city_by_id(city_id)
    if not city:
        raise ValueError(f"未知縣市：{city_id}")
    if not city.get("ready") and not allow_unready:
        raise ValueError(city.get("note") or f"{city.get('label')} 資料包尚未匯入，請先計算或匯入。")
    # 沒指定行政區＝全市；不可沿用上一個縣市的行政區（會變成「臺中市／永康區」）
    dist = district or ""
    if city_id == "tainan" and not str(dist).strip():
        dist = "永康區"
    if not visitor.update(city_id=city_id, district=str(dist).strip()):
        _ACTIVE_CITY_ID = city_id
        _persist_active(city_id, dist or None)
    return get_active_city()


def list_districts(city_id: str | None = None) -> dict:
    city = get_city_by_id(city_id or get_active_city().get("id") or "") or get_active_city()
    city_label = str(city.get("label") or "")
    cid = str(city.get("id") or "")
    districts: list[str] = []
    catalog = ROOT / "cities" / "districts.json"
    if catalog.exists():
        try:
            data = json.loads(catalog.read_text(encoding="utf-8"))
            districts = list(data.get(cid) or [])
        except Exception:
            districts = []
    return {
        "city_id": cid,
        "city_label": city_label,
        "districts": districts,
        "source": "raw_npa" if cid != "tainan" else "clean_tainan",
    }


def city_paths() -> dict:
    """回傳目前資料根：優先作用中專案 pack，否則該縣市就緒專案，再否則 registry data_root。"""
    try:
        from web.projects import find_ready_project_for_city, get_active_project, project_pack_base

        proj = get_active_project()
        if not (proj and proj.get("pack_ready")):
            # 選了縣市但未指定專案時，自動接上該縣市已算好的行政區專案
            city0 = get_active_city()
            cid = str(city0.get("id") or "")
            if cid and cid != "tainan":
                proj = find_ready_project_for_city(cid, city0.get("district") or None)
            elif cid == "tainan" and city0.get("district") and city0.get("district") != "永康區":
                proj = find_ready_project_for_city(cid, city0.get("district"))
            else:
                proj = None
        if proj and proj.get("pack_ready"):
            base = project_pack_base(proj["id"])
            if base is not None:
                return {
                    "base": base,
                    "risk": base / "risk",
                    "features": base / "features",
                    "alerts": base / "alerts",
                    "city": get_active_city(),
                    "project_id": proj["id"],
                }
    except Exception:
        pass

    city = get_active_city()
    root_rel = city.get("data_root") or "."
    # 他市若尚無 cities/{id}/risk，不要指到空目錄
    if root_rel not in {".", ""} and not ((ROOT / root_rel / "risk").exists()):
        root_rel = "."
    base = (ROOT / root_rel).resolve() if root_rel not in {".", ""} else ROOT
    return {
        "base": base,
        "risk": base / "risk",
        "features": base / "features",
        "alerts": base / "alerts",
        "city": city,
        "project_id": None,
    }
