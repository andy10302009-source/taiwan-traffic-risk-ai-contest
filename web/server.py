"""FastAPI：API ＋ 原生靜態前端。"""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from web.cities import get_active_city, list_cities, list_districts, set_active_city
from web.data_loader import (
    ALERTS,
    ROOT,
    YK_BOUNDS,
    YK_CENTER,
    clear_bundle_cache,
    flow_map_points,
    load_bundle,
    map_points,
    missed_public,
    place_label,
    row_to_public,
)
from web import agent as risk_agent
from web import jobs as city_jobs
from web import projects as user_projects

STATIC = ROOT / "static"
MODELS = ROOT / "models"
FEAT = ROOT / "features"
RISK = ROOT / "risk"
DEMO_META = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.json"
CLIPS_META = ROOT / "raw" / "vision_demo" / "clips_meta.json"

app = FastAPI(title="台灣交通路口風險與改善排序系統", version="1.0")

YT_DEMOS = [
    {
        "key": "sev_high",
        "level": "高",
        "severity_label": "嚴重",
        "label": "嚴重｜可能有重大傷亡",
        "video_id": "rWdVBVlCPV8",
        "url": "https://www.youtube.com/watch?v=rWdVBVlCPV8",
        "place": "台中北屯・南興三路／順興街口",
        "why": "無號誌路口碰撞、傷者彈飛需救護；事故約第 25 秒，僅當下標紅框。",
        "accident_sec": 25,
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "無號誌丁字／交叉路口",
            "parties": "汽機車多方衝突",
            "time_of_day": "日間",
        },
        "cause": "無號誌路口未停讓／視線死角導致路口衝突；騎士遭撞彈飛，屬重大傷亡風險。",
        "cause_tags": ["無號誌", "未停讓", "路口衝突", "需救護"],
        "detail": {"n_person": 2, "n_car": 1, "n_motorcycle": 2, "n_conflicts": 4, "score": 14, "level": "高"},
        "score": 14,
    },
    {
        "key": "sev_mid",
        "level": "中",
        "severity_label": "中等",
        "label": "中等｜人車損傷、影響車流",
        "video_id": "eL5HK4Vzhuk",
        "url": "https://www.youtube.com/watch?v=eL5HK4Vzhuk",
        "place": "台中烏日・中山路二段／三民街口",
        "why": "左轉汽車與直行機車碰撞；右下標註片自 YT 第 3 秒起，約第 1 秒已見車禍並標紅框。",
        "accident_sec": 4,
        "pad_before": 1,
        "clip_start_sec": 3,
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "市區幹道交叉口（近超商）",
            "parties": "左轉汽車 × 直行機車",
            "time_of_day": "日間晴朗",
        },
        "cause": "汽車左轉未禮讓對向／側向直行機車，動線交織導致碰撞；機車倒地、路口車流受阻。",
        "cause_tags": ["左轉未讓", "動線交織", "機車倒地", "車流受阻"],
        "detail": {"n_person": 1, "n_car": 2, "n_motorcycle": 2, "n_conflicts": 2, "score": 6, "level": "中"},
        "score": 6,
    },
    {
        "key": "sev_low",
        "level": "低",
        "severity_label": "輕微",
        "label": "輕微｜小挫傷／擦撞",
        "video_id": "aXnCRkBFiBs",
        "url": "https://www.youtube.com/watch?v=aXnCRkBFiBs",
        "place": "新竹竹東・中興路四段｜後照鏡輕微擦撞",
        "why": "後照鏡輕接觸擦撞（較穩畫面）；事故約第 6 秒，僅當下標紅框。",
        "accident_sec": 6,
        "video_info": {
            "source": "行車紀錄器／公開事故影片",
            "road": "一般市區車道並排／交會",
            "parties": "兩車後照鏡輕接觸",
            "time_of_day": "日間",
        },
        "cause": "車道寬度不足或距離判斷失誤，兩車後照鏡輕擦；無明顯倒地，屬輕微財損／擦撞。",
        "cause_tags": ["後照鏡", "側向距離不足", "輕微擦撞"],
        "detail": {"n_person": 0, "n_car": 2, "n_motorcycle": 0, "n_conflicts": 0, "score": 2, "level": "低"},
        "score": 2,
    },
]

RULES = (
    "風險分數（示意代理，非真實事故判定）：\n"
    "- 每人框 +1，每車／機框 +1\n"
    "- 人與車／機框 IoU>0.05 或中心距 < 短邊 40% → 每次衝突 +3\n"
    "- 機車數 ≥3 → +2；人≥3 且車／機≥2 → +2\n"
    "映射：分數 <4 低｜4–8 中｜≥9 高"
)

CLS = {0: "person", 2: "car", 3: "motorcycle"}


@app.get("/api/health")
def health():
    return {"ok": True, "ui": "fastapi+static"}


@app.get("/api/meta")
def meta():
    from web.data_loader import live_eval_pack
    from web.cities import city_paths

    paths = city_paths()
    b = load_bundle()
    df = b["df"]
    live = live_eval_pack()
    city = get_active_city()
    proj = user_projects.get_active_project()
    if (not proj or not proj.get("pack_ready")) and paths.get("project_id"):
        try:
            proj = user_projects.read_manifest(paths["project_id"])
            proj["pack_ready"] = True
        except Exception:
            pass
    train_years = (proj or {}).get("train_years") or ["112", "113"]
    label_year = (proj or {}).get("predict_year") or "114"
    if not proj or not proj.get("pack_ready"):
        train_years = ["112", "113"]
        label_year = "114"
    focus_label = (
        (proj or {}).get("focus_label")
        or city.get("focus_label")
        or city.get("label")
        or "永康區"
    )
    district_name = (proj or {}).get("district") or city.get("district") or ""
    # 內建永康：不要把「（示範範圍）」帶進行政區顯示
    if not district_name and city.get("id") == "tainan":
        district_name = "永康區"
    district_name = str(district_name or "").replace("（示範範圍）", "").strip()
    focus_label = str(focus_label or "").replace("（示範範圍）", "").strip() or focus_label
    city_label = city.get("label") or "臺南市"
    metrics_live = live.get("metrics") or {}
    honesty = metrics_live.get("pack_model_honesty") or {}
    llc = metrics_live.get("label_leak_counterfactual") or {}
    leak_flag = bool(honesty.get("label_year_in_train"))
    infl = llc.get("Capture_inflation_vs_noleak")
    policy = (
        f"訓練年：{','.join(train_years)}；預測／對比年：{label_year}。"
        "同時最多分析一市；匯入專案不改原永康檔。"
    )
    if leak_flag:
        policy += (
            "【誠實揭露】此包 y_train 含答案年，Capture／排序偏樂觀；"
            f"無洩漏 Capture@10%≈{llc.get('Capture_noleak_10pct')}，"
            f"現況≈{llc.get('Capture_current_leaked_10pct')}，"
            f"膨脹≈{infl}。"
        )
    return {
        "center": city.get("center") or YK_CENTER,
        "bounds": city.get("bounds") or YK_BOUNDS,
        "focus_label": focus_label,
        "district": district_name or focus_label,
        "city": city,
        "project": proj,
        "data_source": "project_pack" if paths.get("project_id") else "city_pack",
        "max_active_cities": 1,
        "n_segments": int(len(df)),
        "train_years": train_years,
        "label_year": label_year,
        "policy": policy,
        "label_leak_honesty": {
            "label_year_in_train": leak_flag,
            "Capture_noleak_10pct": llc.get("Capture_noleak_10pct"),
            "Capture_history112_113_10pct": llc.get("Capture_history112_113_10pct"),
            "Capture_current_leaked_10pct": llc.get("Capture_current_leaked_10pct"),
            "Capture_inflation_vs_noleak": infl,
            "MAE_noleak": llc.get("MAE_noleak"),
            "MAE_current_leaked": llc.get("MAE_current_leaked"),
            "note": llc.get("note")
            or honesty.get("note")
            or "若 y_train 含答案年，公開 Capture 不可當無洩漏預測力。",
        },
        "sum_y112": int(df["y_112"].fillna(0).sum()) if "y_112" in df.columns else None,
        "sum_y113": int(df["y_113"].fillna(0).sum()) if "y_113" in df.columns else None,
        "sum_y114": int(df["y_114"].fillna(0).sum()) if "y_114" in df.columns else None,
        "sum_y115": int(df["y_115"].fillna(0).sum()) if "y_115" in df.columns else None,
        "capture": live["capture"],
        "missed": missed_public(),
        "versions": b["versions"],
        "snap": b["snap"],
        "sensitivity": live["sensitivity"],
        "metrics": metrics_live,
        "modeltruth_scorecard": metrics_live.get("modeltruth_scorecard"),
        "modeltruth_consistency": metrics_live.get("modeltruth_consistency"),
        "psi_definition_honesty": metrics_live.get("psi_definition_honesty"),
        "cmf_literature_honesty": (
            lambda audit: (
                {
                    "n_recommend": audit.get("n_recommend"),
                    "cmf_mean": audit.get("cmf_mean"),
                    "p_applicable_mean": audit.get("p_applicable_mean"),
                    "mean_delta_hsm": audit.get("mean_delta"),
                    "top_treatments": audit.get("top_treatments"),
                    "literature_by_treatment": audit.get("literature_by_treatment"),
                    "not_taiwan_calibrated": True,
                    "note": audit.get("note")
                    or "CMF 為文獻／示意係數×適用占比 p，非本市實測校正；不可當保證減量。",
                }
                if audit
                else None
            )
        )(metrics_live.get("cmf_recommend_audit") or {}),
        "prediction_scale": {
            "eb_count": "hsm_annual",
            "psi": "hsm_annual",
            "delta": "hsm_annual",
            "map_r": "legacy_stored_optional",
            "in_model_top10": "r_hsm",
            "note": (
                "計數／PSI／Δ 用年化 HSM；地圖色帶可能仍用混期 r（與年化排序幾乎重合）。"
            ),
        },
        "disclaimer": live["capture"].get("disclaimer", ""),
        "overlay": user_projects.enabled_overlay_points(),
        "caption": (
            (
                "台南市永康區｜特徵年：112–113（①不含答案年）｜①主作品 NB＋EB｜回測見②"
                if (not proj or not proj.get("pack_ready"))
                and (city.get("id") == "tainan")
                else (
                    f"{city_label}{('／' + district_name) if district_name else ''}｜"
                    f"訓練 {','.join(train_years)}→{label_year}｜"
                    + (f"專案 {(proj or {}).get('name')}" if proj else "內建包")
                    + "｜①主作品 NB＋EB｜回測見②"
                )
            )
            + (
                (
                    f"｜⚠含答案年：Capture無洩漏{llc.get('Capture_noleak_10pct')}"
                    f"／現況{llc.get('Capture_current_leaked_10pct')}"
                    f"（+{llc.get('Capture_inflation_vs_noleak')}）"
                    f"｜MAE無洩漏{llc.get('MAE_noleak')}／現況{llc.get('MAE_current_leaked')}"
                )
                if leak_flag and llc
                else ""
            )
        ),
    }


class CityIn(BaseModel):
    city_id: str = Field(..., description="縣市 id，例如 tainan")
    allow_unready: bool = False
    district: str | None = None


@app.get("/api/cities")
def api_cities():
    return list_cities()


@app.get("/api/cities/{city_id}/districts")
def api_city_districts(city_id: str):
    return list_districts(city_id)


@app.post("/api/cities/active")
def api_set_city(body: CityIn):
    # 先處理專案再切縣市，避免舊專案蓋住新縣市標籤
    proj = None
    district = (body.district or "").strip() or None
    try:
        if body.city_id == "tainan" and not district:
            user_projects.set_active_project(None)
        else:
            hit = user_projects.find_ready_project_for_city(body.city_id, district)
            if hit:
                proj = user_projects.set_active_project(hit["id"])
            elif not body.allow_unready:
                user_projects.set_active_project(None)
            else:
                user_projects.set_active_project(None)
    except Exception:
        proj = None
    try:
        city = set_active_city(body.city_id, allow_unready=bool(body.allow_unready))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    clear_bundle_cache()
    return {"ok": True, "city": city, "project": proj, "max_active": 1, "district": district}


class AgentChatIn(BaseModel):
    message: str = ""
    selected_segment_id: str | None = None
    page: str = "/"
    active_project_id: str | None = None
    city_id: str | None = None
    layers: dict | None = None


@app.get("/api/agent/status")
def api_agent_status():
    """本機 Ollama／LLM 連線狀態。"""
    return risk_agent.llm_status()


@app.post("/api/agent/chat")
def api_agent_chat(body: AgentChatIn):
    return risk_agent.chat(
        body.message,
        selected_segment_id=body.selected_segment_id,
        page=body.page,
        active_project_id=body.active_project_id,
        city_id=body.city_id,
        layers=body.layers,
    )


class ProjectIn(BaseModel):
    name: str = "未命名專案"
    type: str = "import_overlay"
    city_id: str | None = None
    train_years: list[str] = Field(default_factory=lambda: ["112", "113"])
    predict_year: str = "115"
    district: str | None = None


class ProjectActiveIn(BaseModel):
    project_id: str | None = None


class RowsPatchIn(BaseModel):
    kind: str = "accidents"
    updates: list[dict] = Field(default_factory=list)
    delete_ids: list[str] = Field(default_factory=list)


class RowsFilterIn(BaseModel):
    kind: str = "accidents"
    action: str = "preview"  # preview | enable | disable | delete
    enabled: str | None = None  # "1" | "0" | None
    has_issues: bool | None = None
    fit_or_test: bool | None = None
    error_marked: bool | None = None
    duplicates_only: bool | None = None
    year: str | None = None
    type_or_treatment: str | None = None
    district: str | None = None
    keyword: str | None = None


class CityRunIn(BaseModel):
    city_id: str
    train_years: list[str] = Field(default_factory=lambda: ["112", "113"])
    predict_year: str = "115"
    project_id: str | None = None
    name: str | None = None
    district: str | None = None


@app.get("/api/projects")
def api_projects():
    return user_projects.list_projects()


@app.post("/api/projects")
def api_create_project(body: ProjectIn):
    return user_projects.create_project(
        body.name,
        type_=body.type,
        city_id=body.city_id,
        train_years=body.train_years,
        predict_year=body.predict_year,
        district=body.district,
    )


@app.post("/api/projects/active")
def api_set_project(body: ProjectActiveIn):
    try:
        proj = user_projects.set_active_project(body.project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    clear_bundle_cache()
    return {"ok": True, "project": proj, "city": get_active_city()}


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    try:
        user_projects.delete_project(project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    clear_bundle_cache()
    return {"ok": True}


@app.get("/api/projects/{project_id}/rows")
def api_project_rows(project_id: str, kind: str = Query("accidents")):
    try:
        return {"kind": kind, "rows": user_projects.list_rows(project_id, kind)}
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e


@app.patch("/api/projects/{project_id}/rows")
def api_patch_rows(project_id: str, body: RowsPatchIn):
    try:
        return user_projects.patch_rows(
            project_id, body.kind, body.updates, delete_ids=body.delete_ids
        )
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/{project_id}/rows/filter")
def api_filter_rows(project_id: str, body: RowsFilterIn):
    """預覽／批次啟用／停用／刪除符合篩選的匯入列（不改地圖程式）。"""
    try:
        ids = user_projects.filter_row_ids(
            project_id,
            body.kind,
            enabled=body.enabled,
            has_issues=body.has_issues,
            fit_or_test=body.fit_or_test,
            error_marked=body.error_marked,
            duplicates_only=body.duplicates_only,
            year=body.year,
            type_or_treatment=body.type_or_treatment,
            district=body.district,
            keyword=body.keyword,
        )
        action = (body.action or "preview").lower()
        if action == "preview":
            return {"ok": True, "action": "preview", "matched": len(ids), "row_ids": ids[:500]}
        if action == "enable":
            return user_projects.patch_rows(
                project_id,
                body.kind,
                [{"row_id": rid, "enabled": True} for rid in ids],
            ) | {"matched": len(ids), "action": "enable"}
        if action == "disable":
            return user_projects.patch_rows(
                project_id,
                body.kind,
                [{"row_id": rid, "enabled": False} for rid in ids],
            ) | {"matched": len(ids), "action": "disable"}
        if action == "delete":
            return user_projects.patch_rows(
                project_id, body.kind, [], delete_ids=ids
            ) | {"matched": len(ids), "action": "delete"}
        raise ValueError("action 須為 preview／enable／disable／delete")
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/projects/{project_id}/import-errors")
def api_import_errors(project_id: str):
    try:
        return user_projects.read_import_errors(project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e


@app.delete("/api/projects/{project_id}/import-errors")
def api_clear_import_errors(project_id: str):
    try:
        return user_projects.clear_import_errors(project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/api/projects/{project_id}/import")
async def api_project_import(
    project_id: str,
    kind: str = Query("accidents"),
    replace: bool = Query(False),
    file: UploadFile = File(...),
):
    raw = await file.read()
    try:
        return user_projects.import_file(
            project_id, kind, raw, file.filename or "upload.csv", replace=replace
        )
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/projects/{project_id}/progress")
def api_project_progress(project_id: str):
    return user_projects.read_progress(project_id)


@app.get("/api/overlay")
def api_overlay():
    return user_projects.enabled_overlay_points()


@app.post("/api/jobs/city-run")
def api_city_run(body: CityRunIn):
    try:
        return city_jobs.start_city_run(
            city_id=body.city_id,
            train_years=body.train_years,
            predict_year=body.predict_year,
            project_id=body.project_id,
            name=body.name,
            district=body.district,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    j = city_jobs.get_job(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return j


@app.get("/api/missed")
def api_missed():
    return missed_public()


@app.get("/api/capture")
def api_capture():
    from web.data_loader import live_eval_pack

    live = live_eval_pack()
    cap = live["capture"]
    rows = [
        {"項目": k, "數值": v}
        for k, v in cap.items()
        if "Capture" in k or "length_coverage" in k
    ]
    return {
        "capture": cap,
        "rows": rows,
        "human": {
            "model_10": cap.get("Capture_model_10pct", 0),
            "hot_10": cap.get("Capture_hotspot113_10pct", 0),
            "rand_10": cap.get("Capture_random_10pct_mean", 0),
            "len_10": cap.get("length_coverage_model_10pct", 0),
            "model_20": cap.get("Capture_model_20pct", 0),
            "model_30": cap.get("Capture_model_30pct", 0),
        },
        "source": "live_recompute",
        "note": "Capture 由目前資料即時重算（非靜態檔複寫）；不是準確率。完整答案年對照請到版面②。",
    }


@app.get("/api/sensitivity")
def api_sensitivity():
    from web.data_loader import live_eval_pack

    return live_eval_pack()["sensitivity"]


@app.get("/api/metrics")
def api_metrics():
    """NB／EB 計數誤差＋公式定義（即時運算）。"""
    from web.data_loader import live_eval_pack

    return live_eval_pack()["metrics"]


@app.get("/api/formula-audit")
def api_formula_audit():
    """核對 EB／CMF 與 HSM 文獻公式一致性＋資料整備摘要。"""
    from web.data_loader import formula_audit

    return formula_audit()


@app.post("/api/cache/clear")
def api_cache_clear():
    clear_bundle_cache()
    return {"ok": True}


@app.get("/api/map")
def api_map(
    layer: str = Query("模型預期風險"),
    ped: bool = False,
    moto: bool = False,
    night: bool = False,
    school: bool = False,
    ix: bool = False,
    seg: bool = False,
    limit: int = 400,
    allow_114: bool = Query(False, description="僅版面②回測可開；版面①預設禁止 114"),
):
    if (not allow_114) and str(layer).startswith("114"):
        layer = "模型預期風險"
    payload = map_points(
        layer, ped=ped, moto=moto, night=night, school=school, ix=ix, seg=seg, limit=limit, as_dict=True
    )
    overlay = user_projects.enabled_overlay_points()
    meta = dict(payload["meta"] or {})
    meta["overlay"] = {
        "n_accidents": len(overlay.get("accidents") or []),
        "n_construction": len(overlay.get("construction") or []),
        "project_id": overlay.get("project_id"),
    }
    return {
        "layer": layer,
        "n": len(payload["points"]),
        "points": payload["points"],
        "meta": meta,
        "user_accidents": overlay.get("accidents") or [],
        "user_construction": overlay.get("construction") or [],
    }


@app.get("/api/segment/{segment_id}")
def api_segment(segment_id: str):
    df = load_bundle()["df"]
    hit = df[df["segment_id"] == segment_id]
    if hit.empty:
        raise HTTPException(404, "segment not found")
    return row_to_public(hit.iloc[0])


@app.get("/api/places")
def api_places(layer: str = Query("模型預期風險"), q: str = "", limit: int = 80):
    pts = map_points(layer, limit=max(limit, 200))
    if q.strip():
        qq = q.strip().lower()
        pts = [p for p in pts if qq in str(p["name"]).lower() or qq in str(p["segment_id"]).lower()]
    pts = sorted(pts, key=lambda p: -float(p["value"]))[:limit]
    mid = load_bundle()["missed"].get("segment_id")
    if mid:
        hit = next((p for p in pts if p["segment_id"] == mid), None)
        if hit is None:
            full = map_points(layer, limit=max(limit, 500))
            hit = next((p for p in full if p["segment_id"] == mid), None)
        if hit:
            pts = [hit] + [p for p in pts if p["segment_id"] != mid]
            pts = pts[:limit]
    return {
        "places": [
            {
                "segment_id": p["segment_id"],
                "name": ("【漏網】" + p["name"]) if p.get("is_missed") else p["name"],
                "value": p["value"],
                "is_missed": bool(p.get("is_missed")),
            }
            for p in pts
        ]
    }


@app.get("/api/budgets/{tier}")
def api_budget(tier: int):
    from web.data_loader import BUDGET_MAX_WAN, BUDGET_MIN_WAN, build_budget

    if tier < BUDGET_MIN_WAN or tier > BUDGET_MAX_WAN:
        raise HTTPException(400, f"budget tier must be {BUDGET_MIN_WAN}–{BUDGET_MAX_WAN} 萬（1億）")
    try:
        b = build_budget(tier)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    df = load_bundle()["df"].set_index("segment_id")
    items = []
    for it in b.get("items", []):
        sid = it["segment_id"]
        if sid in df.index:
            pub = row_to_public(df.loc[sid])
            items.append(
                {
                    **it,
                    "place": pub["name"],
                    "reasons_text": pub["reasons_text"],
                    "improve": pub["improve"],
                    "why_selected": it.get("why_selected") or "",
                    "priority_rank": it.get("priority_rank"),
                    "benefit_per_cost": it.get("benefit_per_cost"),
                }
            )
        else:
            items.append(it)
    not_sel = []
    for it in b.get("not_selected_high_risk", [])[:15]:
        sid = it.get("segment_id")
        if sid in df.index:
            pub = row_to_public(df.loc[sid])
            not_sel.append(
                {
                    **it,
                    "place": pub["name"],
                    "reasons_text": pub["reasons_text"],
                    "improve": pub["improve"],
                    "why_deferred": it.get("why_deferred") or "",
                }
            )
        else:
            not_sel.append(it)
    return {
        "tier": tier,
        "n": b.get("n"),
        "spent": b.get("spent"),
        "budget": b.get("budget"),
        "remain": b.get("remain"),
        "delta_model": b.get("delta_model"),
        "delta_hotspot_same_budget": b.get("delta_hotspot_same_budget"),
        "disclaimer": b.get("disclaimer"),
        "note": b.get("note"),
        "selection_rule": b.get("selection_rule"),
        "items": items,
        "not_selected_high_risk": not_sel,
        "min": BUDGET_MIN_WAN,
        "max": BUDGET_MAX_WAN,
    }


@app.get("/api/capture-curve")
def capture_curve():
    from web.data_loader import live_eval_pack

    live = live_eval_pack()
    cap = live["capture"]
    rows = []
    for pct in (10, 20, 30):
        key = f"{pct}pct"
        rows.append(
            {
                "pct": pct,
                "model": round(float(cap.get(f"Capture_model_{key}", 0)) * 100, 4),
                "hot112": round(float(cap.get(f"Capture_hotspot112_{key}", 0)) * 100, 4),
                "hot113": round(float(cap.get(f"Capture_hotspot113_{key}", 0)) * 100, 4),
                "random": round(float(cap.get(f"Capture_random_{key}_mean", 0)) * 100, 4),
            }
        )
    return {
        "rows": rows,
        "source": "live_recompute",
        "note": "皆以 114 真實事故為答案；數值即時重算。114 本身不做排序線。",
    }


@app.get("/api/scatter-top10")
def scatter_top10():
    df = load_bundle()["df"]
    top = df.nlargest(max(1, int(len(df) * 0.10)), "r")
    pts = [
        {
            "name": place_label(r),
            "eb": float(min(float(r["eb"]), 40)),
            "y_114": float(min(float(r["y_114"]), 40)),
        }
        for _, r in top.iterrows()
    ]
    hit = int((top["y_114"].fillna(0) > 0).sum())
    return {"points": pts, "n": len(top), "hit": hit, "hit_rate": hit / max(len(top), 1)}


@app.get("/api/residual-scatter")
def residual_scatter(limit: int = Query(480, ge=80, le=1200)):
    """殘差圖：y_114 − EB_annual；正殘差＝低估／漏網風險。"""
    from web.data_loader import live_eval_pack

    df = load_bundle()["df"].copy()
    if "y_114" not in df.columns:
        raise HTTPException(400, "缺少 y_114")
    if "eb_hsm_annual" in df.columns:
        eb = df["eb_hsm_annual"].fillna(0).astype(float)
        eb_label = "EB_annual（HSM）"
    else:
        eb = df["eb"].fillna(0).astype(float) if "eb" in df.columns else pd.Series(0.0, index=df.index)
        eb_label = "EB（儲存）"
    y114 = df["y_114"].fillna(0).astype(float)
    resid = y114 - eb
    tmp = df.copy()
    tmp["_eb"] = eb
    tmp["_y114"] = y114
    tmp["_resid"] = resid
    # 密度抽樣：大殘差必留＋其餘隨機，避免全點過密
    under_cut = float(tmp["_resid"].quantile(0.92)) if len(tmp) else 0.0
    over_cut = float(tmp["_resid"].quantile(0.08)) if len(tmp) else 0.0
    must = tmp[(tmp["_resid"] >= under_cut) | (tmp["_resid"] <= over_cut)]
    rest = tmp.drop(index=must.index, errors="ignore")
    n_rest = max(0, int(limit) - len(must))
    if n_rest > 0 and len(rest):
        rest = rest.sample(n=min(n_rest, len(rest)), random_state=42)
    else:
        rest = rest.iloc[0:0]
    show = pd.concat([must, rest]).head(int(limit))
    pts = []
    for _, r in show.iterrows():
        pts.append(
            {
                "name": place_label(r),
                "segment_id": str(r.get("segment_id") or ""),
                "eb": round(float(min(float(r["_eb"]), 35)), 4),
                "y_114": round(float(min(float(r["_y114"]), 40)), 2),
                "resid": round(float(max(min(float(r["_resid"]), 25), -15)), 4),
                "kind": "under"
                if float(r["_resid"]) >= max(under_cut, 1.0)
                else ("over" if float(r["_resid"]) <= min(over_cut, -0.5) else "mid"),
            }
        )
    live = live_eval_pack()
    m = live.get("metrics") or {}
    under = m.get("top_underpredictions") or []
    # 以即時 bundle 的交界路名覆蓋 metrics 內「路口_IX…」佔位名
    by_id = df.set_index("segment_id", drop=False)
    top_under = []
    for x in under[:5]:
        sid = str(x.get("segment_id") or "")
        label = x.get("name") or sid
        if sid and sid in by_id.index:
            try:
                row = by_id.loc[sid]
                if isinstance(row, pd.DataFrame):
                    row = row.iloc[0]
                label = place_label(row)
            except Exception:
                label = label
        if str(label).startswith("路口_") or not str(label).strip() or str(label) in {"（交叉路口）", "（未知名路段）"}:
            label = sid or "—"
        top_under.append(
            {
                "segment_id": sid,
                "name": label,
                "eb": x.get("eb"),
                "y_114": x.get("y_114"),
                "resid": x.get("resid"),
            }
        )
    return {
        "points": pts,
        "n": len(pts),
        "n_all": int(len(tmp)),
        "eb_label": eb_label,
        "mean_resid": round(float(resid.mean()), 4),
        "mae": round(float(resid.abs().mean()), 4),
        "under_share": round(float((resid > 0).mean()), 4),
        "top_under": top_under,
        "note": m.get("underprediction_note")
        or "殘差＝114−EB；正值＝模型低估（漏網風險），負值＝高估。",
    }


@app.get("/api/calibration-curve")
def calibration_curve():
    """校準曲線：依 EB 十分位，比較預測平均 vs 114 平均。"""
    from web.data_loader import live_eval_pack

    live = live_eval_pack()
    m = live.get("metrics") or {}
    bins = m.get("calibration_by_eb_decile") or []
    if not bins:
        # 即時備援：與 live_eval 同邏輯的十分位
        df = load_bundle()["df"]
        eb = (
            df["eb_hsm_annual"].fillna(0).astype(float)
            if "eb_hsm_annual" in df.columns
            else df["eb"].fillna(0).astype(float)
        )
        y114 = df["y_114"].fillna(0).astype(float)
        tmp = pd.DataFrame({"eb": eb, "y_114": y114})
        tmp["decile"] = pd.qcut(tmp["eb"].rank(method="first"), 10, labels=False) + 1
        bins = []
        for d, g in tmp.groupby("decile"):
            bins.append(
                {
                    "decile": int(d),
                    "n": int(len(g)),
                    "eb_mean": round(float(g["eb"].mean()), 4),
                    "y114_mean": round(float(g["y_114"].mean()), 4),
                }
            )
    spear = m.get("spearman_eb_y114") or {}
    lin = m.get("eb_calibration_linear") or {}
    return {
        "bins": bins,
        "note": m.get("calibration_note")
        or "十分位平均：若校準良好，EB 平均應接近 114 平均（接近對角）。",
        "spearman_rho": spear.get("rho"),
        "mae_raw": lin.get("MAE") or lin.get("MAE_raw"),
        "mae_calibrated": lin.get("MAE_calibrated"),
    }


@app.get("/api/top15")
def top15():
    df = load_bundle()["df"]
    top = df.nlargest(15, "r")
    rows = []
    for _, r in top.iterrows():
        rows.append(
            {
                "place": place_label(r),
                "eb": round(float(r["eb"]), 2),
                "r": round(float(r["r"]), 3),
                "y_train": int(r.get("y_train") or 0),
                "y_114": int(r.get("y_114") or 0),
                "hit": "✓" if int(r.get("y_114") or 0) > 0 else "—",
            }
        )
    return {"rows": rows}


def _read_alerts() -> list:
    ALERTS.mkdir(parents=True, exist_ok=True)
    path = ALERTS / "log.json"
    if not path.exists():
        path.write_text("[]", encoding="utf-8")
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return list(data.get("alerts", []))
    return []


@app.get("/api/alerts")
def alerts():
    logs = _read_alerts()
    return {"alerts": logs[:30]}


class AlertIn(BaseModel):
    level: str = Field(..., description="高／中／低")
    note: str = ""
    place: str = ""
    source: str = "youtube"
    severity: str = ""
    detail: dict | None = None
    youtube_url: str = ""
    rtsp: str = ""
    status: str = "模擬通報"


@app.post("/api/alerts")
def post_alert(body: AlertIn):
    level = body.level if body.level in {"高", "中", "低"} else "中"
    entry = {
        "time": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "level": level,
        "severity": body.severity or level,
        "note": body.note or f"模擬通報｜等級 {level}",
        "place": body.place,
        "source": body.source,
        "detail": body.detail or {},
        "youtube_url": body.youtube_url,
        "rtsp": body.rtsp,
        "status": body.status,
        "channel": "alerts/log.json",
        "real_110": False,
    }
    logs = _read_alerts()
    logs.insert(0, entry)
    logs = logs[:100]
    (ALERTS / "log.json").write_text(json.dumps(logs, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "alert": entry, "n": len(logs)}


@app.get("/api/budgets/{tier}/csv")
def budget_csv(tier: int):
    from web.data_loader import BUDGET_MAX_WAN, BUDGET_MIN_WAN, build_budget

    if tier < BUDGET_MIN_WAN or tier > BUDGET_MAX_WAN:
        raise HTTPException(400, f"budget tier must be {BUDGET_MIN_WAN}–{BUDGET_MAX_WAN} 萬（1億）")
    try:
        b = build_budget(tier)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    df = load_bundle()["df"].set_index("segment_id")
    lines = ["順位,地點,可能原因,為何先修,具體建議更改方案,模擬少件,成本,效益成本比"]
    for it in b.get("items", []):
        sid = it["segment_id"]
        why = str(it.get("why_selected") or "").replace(",", "，").replace("\n", " ")
        rank = it.get("priority_rank") or ""
        bpc = it.get("benefit_per_cost") or ""
        if sid in df.index:
            pub = row_to_public(df.loc[sid])
            place = pub["name"].replace(",", "，")
            reason = pub["reasons_text"].replace(",", "，")
            plan = (pub["improve"].get("short") or pub["improve"].get("plan") or "").replace(",", "，")
            delta = pub.get("delta", it.get("delta", ""))
            cost = pub.get("cost_level", it.get("cost_level", "—"))
        else:
            place = str(it.get("name") or sid).replace(",", "，")
            reason = "—"
            plan = str(it.get("treatment") or "").replace(",", "，")
            delta = it.get("delta", "")
            cost = it.get("cost_level", "—")
        lines.append(f"{rank},{place},{reason},{why},{plan},{delta},{cost},{bpc}")
    lines.append("")
    lines.append("暫緩地點,可能原因,為何暫不處理,建議工法,單位風險r,成本")
    for it in b.get("not_selected_high_risk", [])[:15]:
        sid = it.get("segment_id")
        why = str(it.get("why_deferred") or "").replace(",", "，").replace("\n", " ")
        if sid in df.index:
            pub = row_to_public(df.loc[sid])
            place = pub["name"].replace(",", "，")
            reason = pub["reasons_text"].replace(",", "，")
            plan = (pub["improve"].get("short") or "").replace(",", "，")
        else:
            place = str(it.get("name") or sid).replace(",", "，")
            reason = "—"
            plan = str(it.get("treatment") or "").replace(",", "，")
        lines.append(
            f"{place},{reason},{why},{plan},{it.get('r','')},{it.get('cost_level') or it.get('cost') or '—'}"
        )
    raw = ("\ufeff" + "\n".join(lines)).encode("utf-8")
    return Response(
        content=raw,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="budget_{tier}.csv"'},
    )


@app.get("/api/flow")
def api_flow(
    phase: str = Query("before", description="before|after"),
    tier: int = Query(1000, ge=100, le=10000),
    selected: str = Query("", description="逗號分隔 segment_id；空則用預算檔預設"),
    limit: int = 420,
    time_slot: str = Query("day", description="peak_am|day|peak_pm|night|weekend"),
    weather: str = Query("clear", description="clear|cloudy|rain_light|rain_heavy"),
):
    ids = [x.strip() for x in selected.split(",") if x.strip()] if selected else None
    if not ids:
        from web.data_loader import build_budget

        ids = [x["segment_id"] for x in build_budget(tier).get("items", [])]
    phase = "after" if phase == "after" else "before"
    return flow_map_points(
        ids,
        phase=phase,
        limit=limit,
        tier=tier,
        time_slot=time_slot,
        weather=weather,
    )


@app.get("/api/flow/scenario-options")
def api_flow_scenario_options():
    from web.data_loader import flow_scenario_meta

    return flow_scenario_meta()


@app.get("/api/vision/demos")
def vision_demos():
    demos = [dict(d) for d in YT_DEMOS]
    ann_meta = FEAT / "yolo_annotated" / "yt_demos_meta.json"
    by_level = {}
    if ann_meta.exists():
        try:
            by_level = json.loads(ann_meta.read_text(encoding="utf-8"))
        except Exception:
            by_level = {}
    if not by_level and CLIPS_META.exists():
        try:
            by_level = json.loads(CLIPS_META.read_text(encoding="utf-8")).get("yt_annotated") or {}
        except Exception:
            by_level = {}
    for d in demos:
        extra = by_level.get(d["level"]) or by_level.get(d.get("key")) or {}
        if extra.get("annotated_image"):
            d["annotated_image"] = extra["annotated_image"]
        else:
            # 慣例檔名備援
            guess = FEAT / "yolo_annotated" / f"yt_{d['key']}_still.jpg"
            if guess.exists():
                d["annotated_image"] = f"/media-yolo/{guess.name}"
        if extra.get("annotated_video"):
            d["annotated_video"] = extra["annotated_video"]
        else:
            guess_v = FEAT / "yolo_annotated" / f"yt_{d['key']}_ann.mp4"
            if guess_v.exists():
                d["annotated_video"] = f"/media-yolo/{guess_v.name}"
        # 檔案 mtime 做媒體快取破壞，避免右上截圖卡舊圖
        for field, name in (
            ("annotated_image", f"yt_{d['key']}_still.jpg"),
            ("annotated_video", f"yt_{d['key']}_ann.mp4"),
        ):
            url = d.get(field)
            if not url:
                continue
            p = FEAT / "yolo_annotated" / Path(str(url).split("?")[0]).name
            if not p.exists():
                p = FEAT / "yolo_annotated" / name
            if p.exists():
                ver = int(p.stat().st_mtime)
                sep = "&" if "?" in str(url) else "?"
                d[field] = f"{str(url).split('?')[0]}{sep}v={ver}"
        if extra.get("accident_sec") is not None:
            d["accident_sec"] = extra["accident_sec"]
        peak = extra.get("peak") or {}
        if peak:
            d["peak"] = peak
        # 標註片相對事故秒（依 pad_before／clip_start）
        acc = float(d.get("accident_sec") or 0)
        if extra.get("clip_start_sec") is not None:
            d["clip_start_sec"] = float(extra["clip_start_sec"])
        elif d.get("clip_start_sec") is not None:
            d["clip_start_sec"] = float(d["clip_start_sec"])
        pad = float(extra.get("pad_before") or d.get("pad_before") or 6.0)
        if d.get("clip_start_sec") is not None:
            pad = max(0.0, acc - float(d["clip_start_sec"]))
        if extra.get("accident_rel_sec") is not None:
            d["accident_rel_sec"] = float(extra["accident_rel_sec"])
        else:
            d["accident_rel_sec"] = min(pad, max(0.0, acc)) if pad else acc
        d["pad_before"] = pad
    return {"demos": demos, "rules": RULES}


@app.get("/api/vision/demo-meta")
def vision_demo_meta():
    if DEMO_META.exists():
        return json.loads(DEMO_META.read_text(encoding="utf-8"))
    return {"frames": [], "note": "尚無 yongkang_risk_sim.json"}


@app.get("/api/vision/clips")
def vision_clips():
    """事故前／中／後裁切＋YOLO 標註示意（非真實永康 CCTV）。"""
    if CLIPS_META.exists():
        data = json.loads(CLIPS_META.read_text(encoding="utf-8"))
        data["ok"] = True
        return data
    return {
        "ok": False,
        "has_real_cctv": False,
        "source_note": "尚無 clips_meta.json；請先產生事故前中後裁切。",
        "clips": {},
        "risk_report": {},
    }


@app.get("/api/vision/linked-segment")
def vision_linked():
    b = load_bundle()
    df = b["df"]
    mid = b["missed"].get("segment_id")
    if mid and mid in set(df["segment_id"]):
        row = df[df["segment_id"] == mid].iloc[0]
    elif len(df):
        row = df.nlargest(1, "r").iloc[0]
    else:
        raise HTTPException(404, "no segment")
    pub = row_to_public(row)
    return {
        "segment": pub,
        "reasons_text": pub["reasons_text"],
        "improve": pub["improve"],
    }


def _iou(a, b) -> float:
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    if inter <= 0:
        return 0.0
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    return inter / max(area_a + area_b - inter, 1e-9)


def _score_detections(boxes: list[dict]) -> tuple[int, str, dict]:
    persons = [b for b in boxes if b["cls"] == "person"]
    vehicles = [b for b in boxes if b["cls"] in ("car", "motorcycle")]
    motos = [b for b in boxes if b["cls"] == "motorcycle"]
    score = len(boxes)
    conflicts = 0
    for p in persons:
        for v in vehicles:
            pa, va = p["xyxy"], v["xyxy"]
            cx1, cy1 = (pa[0] + pa[2]) / 2, (pa[1] + pa[3]) / 2
            cx2, cy2 = (va[0] + va[2]) / 2, (va[1] + va[3]) / 2
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
            short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
            if _iou(pa, va) > 0.05 or dist < 0.4 * max(short, 1):
                conflicts += 1
                score += 3
    if len(motos) >= 3:
        score += 2
    if len(persons) >= 3 and len(vehicles) >= 2:
        score += 2
    level = "高" if score >= 9 else ("中" if score >= 4 else "低")
    detail = {
        "n_person": len(persons),
        "n_car": len([b for b in boxes if b["cls"] == "car"]),
        "n_motorcycle": len(motos),
        "n_conflicts": conflicts,
        "score": score,
        "level": level,
    }
    return score, level, detail


@app.post("/api/vision/analyze")
async def vision_analyze(file: UploadFile = File(...)):
    """上傳圖／短影片 → YOLO 人／車／機＋風險代理分數。"""
    try:
        import cv2
        from ultralytics import YOLO
    except Exception as e:
        raise HTTPException(503, f"YOLO／OpenCV 不可用：{e}") from e

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空檔案")
    suffix = Path(file.filename or "upload.jpg").suffix.lower() or ".jpg"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(raw)
        path = Path(tmp.name)

    frames = []
    try:
        if suffix in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
            im = cv2.imread(str(path))
            if im is not None:
                frames = [im]
        else:
            cap = cv2.VideoCapture(str(path))
            if cap.isOpened():
                n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                idxs = np.linspace(0, max(n - 1, 0), num=min(6, max(n, 1)), dtype=int)
                for i in idxs:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
                    ok, fr = cap.read()
                    if ok:
                        frames.append(fr)
            cap.release()
    finally:
        path.unlink(missing_ok=True)

    if not frames:
        raise HTTPException(400, "無法讀取影像／影片影格")

    weights = MODELS / "yolov8n.pt"
    try:
        model = YOLO(str(weights) if weights.exists() else "yolov8n.pt")
    except Exception as e:
        raise HTTPException(503, f"YOLO 模型載入失敗：{e}") from e

    out_dir = FEAT / "yolo_annotated"
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    best = None
    for i, fr in enumerate(frames):
        res = model.predict(fr, verbose=False, conf=0.25)[0]
        boxes = []
        if res.boxes is not None:
            for box in res.boxes:
                cls_id = int(box.cls.item())
                name = CLS.get(cls_id)
                if not name:
                    continue
                boxes.append({"cls": name, "conf": float(box.conf.item()), "xyxy": box.xyxy[0].tolist()})
        score, level, detail = _score_detections(boxes)
        annotated = fr.copy()
        colors = {"person": (40, 180, 40), "car": (40, 40, 220), "motorcycle": (220, 140, 40)}
        labels = {"person": "person", "car": "car", "motorcycle": "motorcycle"}
        persons = [b for b in boxes if b["cls"] == "person"]
        vehicles = [b for b in boxes if b["cls"] in ("car", "motorcycle")]
        accident_boxes = []
        for p in persons:
            for v in vehicles:
                pa, va = p["xyxy"], v["xyxy"]
                if _iou(pa, va) > 0.05:
                    accident_boxes.append(
                        [
                            min(pa[0], va[0]),
                            min(pa[1], va[1]),
                            max(pa[2], va[2]),
                            max(pa[3], va[3]),
                        ]
                    )
                else:
                    cx1, cy1 = (pa[0] + pa[2]) / 2, (pa[1] + pa[3]) / 2
                    cx2, cy2 = (va[0] + va[2]) / 2, (va[1] + va[3]) / 2
                    dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
                    short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
                    if dist < 0.4 * max(short, 1):
                        accident_boxes.append(
                            [
                                min(pa[0], va[0]),
                                min(pa[1], va[1]),
                                max(pa[2], va[2]),
                                max(pa[3], va[3]),
                            ]
                        )
        for b in boxes:
            x1, y1, x2, y2 = map(int, b["xyxy"])
            c = colors.get(b["cls"], (200, 200, 200))
            cv2.rectangle(annotated, (x1, y1), (x2, y2), c, 2)
            cv2.putText(
                annotated,
                labels.get(b["cls"], b["cls"]),
                (x1, max(y1 - 6, 12)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                c,
                2,
            )
        for ab in accident_boxes:
            x1, y1, x2, y2 = map(int, ab)
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 3)
            cv2.putText(
                annotated,
                "ACCIDENT",
                (x1, max(y1 - 8, 14)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 0, 255),
                2,
            )
        out_name = f"upload_{datetime.now().strftime('%H%M%S')}_{i}.jpg"
        out_path = out_dir / out_name
        cv2.imwrite(str(out_path), annotated)
        item = {
            "frame": i,
            "level": level,
            "score": score,
            "detail": detail,
            "n_accident_boxes": len(accident_boxes),
            "image": f"/media-yolo/{out_name}",
            "report": (
                f"風險{level}（分數 {score}）：行人 {detail['n_person']}、汽車 {detail['n_car']}、"
                f"機車 {detail['n_motorcycle']}、衝突 {detail['n_conflicts']}。"
                + (
                    "建議模擬通報警局／救援（非真 110）。"
                    if level == "高"
                    else ("建議加強監看。" if level == "中" else "持續監看。")
                )
            ),
        }
        results.append(item)
        if best is None or score > best["score"]:
            best = item

    return {"ok": True, "n_frames": len(results), "best": best, "frames": results, "rules": RULES}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/traffic")
def traffic_page():
    return FileResponse(STATIC / "traffic.html")


@app.get("/vision")
def vision_page():
    return FileResponse(STATIC / "vision.html")


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")
app.mount("/media", StaticFiles(directory=str(ROOT / "raw" / "vision_demo")), name="media")
(FEAT / "yolo_annotated").mkdir(parents=True, exist_ok=True)
app.mount("/media-yolo", StaticFiles(directory=str(FEAT / "yolo_annotated")), name="media-yolo")


def main():
    import uvicorn

    uvicorn.run("web.server:app", host="0.0.0.0", port=8000, reload=False)


if __name__ == "__main__":
    main()
