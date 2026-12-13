"""FastAPI：API ＋ 原生靜態前端。"""

from __future__ import annotations

import json
import math
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from web.cities import get_active_city, get_city_by_id, list_cities, list_districts, set_active_city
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
from web import visitor

STATIC = ROOT / "static"
MODELS = ROOT / "models"
FEAT = ROOT / "features"
RISK = ROOT / "risk"
DEMO_META = ROOT / "raw" / "vision_demo" / "yongkang_risk_sim.json"
CLIPS_META = ROOT / "raw" / "vision_demo" / "clips_meta.json"

app = FastAPI(title="台灣交通路口風險與改善排序系統", version="1.0")


@app.exception_handler(user_projects.ProjectIdError)
def _bad_project_id(request: Request, exc: user_projects.ProjectIdError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


def _forwarded_prefix(request: Request) -> str:
    raw = (
        request.headers.get("x-forwarded-prefix")
        or request.headers.get("x-script-name")
        or request.scope.get("root_path")
        or ""
    )
    p = str(raw).strip()
    if not p:
        return ""
    if not p.startswith("/"):
        p = "/" + p
    # 前綴會寫進 HTML／script，只接受一般路徑字元
    if not re.fullmatch(r"(?:/[\w\-.~]+)+/?", p):
        return ""
    return p.rstrip("/")


def _rewrite_html_for_prefix(html: str, prefix: str) -> str:
    """Make absolute /static /api /traffic /vision / links work under nginx prefix."""
    if not prefix or not html:
        return html
    # Inject APP_BASE before other scripts so client fetch/nav also stay under prefix.
    boot = f'<script>window.APP_BASE="{prefix}";</script>'
    if "window.APP_BASE" not in html:
        if "<head>" in html:
            html = html.replace("<head>", "<head>" + boot, 1)
        else:
            html = boot + html
    repl = [
        ('href="/static/', f'href="{prefix}/static/'),
        ('src="/static/', f'src="{prefix}/static/'),
        ('href="/media/', f'href="{prefix}/media/'),
        ('src="/media/', f'src="{prefix}/media/'),
        ('href="/media-yolo/', f'href="{prefix}/media-yolo/'),
        ('src="/media-yolo/', f'src="{prefix}/media-yolo/'),
        ('href="/api/', f'href="{prefix}/api/'),
        ('href="/traffic"', f'href="{prefix}/traffic"'),
        ('href="/vision"', f'href="{prefix}/vision"'),
        ("href='/traffic'", f"href='{prefix}/traffic'"),
        ("href='/vision'", f"href='{prefix}/vision'"),
        ('href="/"', f'href="{prefix}/"'),
        ("href='/'", f"href='{prefix}/'"),
    ]
    for a, b in repl:
        html = html.replace(a, b)
    return html


class _PrefixHtmlMiddleware(BaseHTTPMiddleware):
    """Rewrite HTML asset/nav URLs when reverse-proxied under /III_Demo/Andy/traffic."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        prefix = _forwarded_prefix(request)
        if not prefix:
            return response
        ctype = (response.headers.get("content-type") or getattr(response, "media_type", None) or "").lower()
        path = request.url.path or ""
        looks_html = ("text/html" in ctype) or path in {"/", "/traffic", "/vision"} or path.endswith(".html")
        if not looks_html:
            return response

        body = b""
        try:
            if hasattr(response, "body_iterator"):
                async for chunk in response.body_iterator:
                    body += chunk if isinstance(chunk, (bytes, bytearray)) else str(chunk).encode("utf-8")
            elif getattr(response, "body", None) is not None:
                raw = response.body
                body = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
            else:
                return response
        except Exception:
            return response

        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return Response(content=body, status_code=response.status_code, media_type=ctype or "text/html")

        text = _rewrite_html_for_prefix(text, prefix)
        headers = {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in {"content-length", "content-encoding"}
        }
        return HTMLResponse(content=text, status_code=response.status_code, headers=headers)


class _StaticCacheMiddleware(BaseHTTPMiddleware):
    """Cache fingerprinted static assets to speed remote loads."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        path = request.url.path or ""
        if "/api/" in path:
            # 內容依訪客選的縣市而不同，中途的代理與瀏覽器都不可留存
            response.headers.setdefault("Cache-Control", "no-store")
        elif "/static/" in path:
            if any(path.endswith(ext) for ext in (".js", ".css", ".woff2", ".png", ".jpg", ".svg")):
                response.headers.setdefault("Cache-Control", "public, max-age=86400")
        elif response.headers.get("content-type", "").startswith("text/html"):
            # 網頁本身要每次確認新版，否則改了 ?v= 瀏覽器仍可能用舊頁
            response.headers.setdefault("Cache-Control", "no-cache")
        return response


# Middleware order: first added = innermost on response.
# Rewrite HTML before gzip so prefix fix is not compressed away.
app.add_middleware(_PrefixHtmlMiddleware)
app.add_middleware(_StaticCacheMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(visitor.VisitorMiddleware)  # 最外層：每位訪客各自的縣市選擇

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
    "風險分數（示意代理，非真實事故判定／非司法鑑定）：\n"
    "- 每個偵測框（行人／汽機車／公車／卡車／腳踏車）+1\n"
    "- 人與載具 IoU>0.05 或中心距 < 短邊 40% → 每次衝突 +3\n"
    "- 載具彼此近距／IoU>0.02 → 每次 +2（車－車交織示意）\n"
    "- 機車≥3 → +2；人≥3 且載具≥2 → +2\n"
    "映射：分數 <4 低｜4–8 中｜≥9 高\n"
    "畫圖：框＋中文＋#track_id＋信心｜HUD(L/S/P/C/M/V/X)｜粗紅衝突框｜跨影格行駛線\n"
    "回報：示意事故原因｜建設不足是否可能相關｜對讀①如何改（非鑑定結論）"
)

# COCO 類別（延伸 demo 主要用行人／汽機車；公車／卡車／腳踏車一併可畫）
CLS = {
    0: "person",
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}
CLS_ZH = {
    "person": "行人",
    "bicycle": "腳踏車",
    "car": "汽車",
    "motorcycle": "機車",
    "bus": "公車",
    "truck": "卡車",
}
VEHICLE_CLS = {"car", "motorcycle", "bus", "truck", "bicycle"}


@app.get("/api/health")
def health():
    return {"ok": True, "ui": "fastapi+static"}


@app.get("/api/meta")
def meta():
    from web.data_loader import is_v2, live_eval_pack, train_label_of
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
        train_years = b["capture"].get("train_years") or ["112", "113"]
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
    # 標籤必須跟實際資料一致：所選區尚未計算時，資料是別區的，要明講
    picked = str(city.get("district") or "").strip()
    center, bounds = city.get("center") or YK_CENTER, city.get("bounds") or YK_BOUNDS
    has_pack = bool(proj and proj.get("pack_ready"))
    pending_note = ""
    if not has_pack and paths["base"] == ROOT and (city.get("id") != "tainan" or district_name != "永康區"):
        pending_note = f"⚠{city_label}{picked}尚未計算，目前顯示臺南市永康區"
        city_label, district_name, focus_label = "臺南市", "永康區", "永康區"
        center, bounds = YK_CENTER, YK_BOUNDS
    elif has_pack:
        center, bounds = proj.get("center") or center, proj.get("bounds") or bounds
        if picked and district_name and picked != district_name:
            pending_note = f"⚠{city_label}{picked}尚未計算，目前顯示{district_name}"
    if b.get("n_orphan"):
        pending_note = "｜".join(
            x for x in (pending_note, f"⚠伺服器資料檔版本不一致（{b['n_orphan']} 個單元對不到路網），數字僅供參考") if x
        )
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
        "center": center,
        "bounds": bounds,
        "pending_note": pending_note,
        "focus_label": focus_label,
        "district": district_name or focus_label,
        "city": city,
        "project": proj,
        "data_source": "project_pack" if paths.get("project_id") else "city_pack",
        "max_active_cities": 1,
        "n_segments": int(len(df)),
        "train_years": train_years,
        "train_label": "112–114" if leak_flag else train_label_of(df),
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
            "map_r": "eb_annual_per_site" if is_v2(df) else "legacy_stored_optional",
            "in_model_top10": "r_hsm",
            "note": "計數／PSI／Δ 與地圖色階都用年化 EB（每處每年期望件數）。" if is_v2(df) else (
                "計數／PSI／Δ 用年化 HSM；地圖色帶可能仍用混期 r（與年化排序幾乎重合）。"
            ),
        },
        "disclaimer": live["capture"].get("disclaimer", ""),
        "overlay": user_projects.enabled_overlay_points(),
        "caption": (
            (f"{pending_note}｜" if pending_note else "")
            + (
                f"臺南市永康區｜特徵年：{train_label_of(df)}（①不含答案年）｜①主作品 跨區基準＋EB｜回測見②"
                if (not proj or not proj.get("pack_ready"))
                and (city_label == "臺南市")
                else (
                    f"{city_label}{('／' + district_name) if district_name else ''}｜"
                    f"訓練 {','.join(train_years)}→{label_year}｜"
                    + (f"專案 {(proj or {}).get('name')}" if proj else "內建包")
                    + ("｜①主作品 跨區基準＋EB｜回測見②" if is_v2(df) else "｜舊版算法 NB＋EB｜回測見②")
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
    """切換分析縣市／行政區。與專案分開：不自動改作用中專案（改縣市時清空專案）。"""
    district = (body.district or "").strip() or None
    if body.city_id == "tainan" and district is None:
        district = "永康區"
    if not get_city_by_id(body.city_id):
        raise HTTPException(400, f"未知縣市：{body.city_id}")
    # 縣市與專案分開：手動選縣市時清空專案，避免兩邊互相蓋掉
    try:
        user_projects.set_active_project(None)
    except Exception:
        pass
    try:
        city = set_active_city(
            body.city_id,
            allow_unready=bool(body.allow_unready),
            district=district,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if visitor.state() is None:  # 網頁訪客各有自己的快取，切換時不必清掉別人的
        clear_bundle_cache()
    return {
        "ok": True,
        "city": city,
        "project": None,
        "max_active": 1,
        "district": city.get("district") or district,
    }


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
    """選專案：同步上方分析縣市／行政區；空白＝不使用專案，回到臺南永康（預設）。"""
    try:
        proj = user_projects.set_active_project(body.project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    if proj is None:
        # 空白｜不使用專案 → 臺南市／永康區（預設）內建包
        set_active_city("tainan", district="永康區")
    else:
        # 選專案時把上方縣市／行政區改成專案範圍
        cid = str(proj.get("city_id") or "").strip()
        dist = str(proj.get("district") or "").strip() or None
        if cid:
            try:
                set_active_city(cid, allow_unready=True, district=dist)
            except ValueError:
                pass
    if visitor.state() is None:  # 網頁訪客各有自己的快取，切換時不必清掉別人的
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
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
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
    limit: int = Query(400, ge=1, le=5000),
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
def api_places(layer: str = Query("模型預期風險"), q: str = "", limit: int = Query(80, ge=1, le=5000)):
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
    limit: int = Query(420, ge=1, le=5000),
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
        "link_note": (
            "對讀主系統＝版面①目前分析範圍的路段卡（漏網／高風險示意）；"
            "YouTube 與事故裁切為公開示範片，不是同一路口真實監視畫面。"
        ),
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
    vehicles = [b for b in boxes if b["cls"] in VEHICLE_CLS]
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
    # 車－車近距也計一次衝突代理（示意動線交織）
    for i, a in enumerate(vehicles):
        for b in vehicles[i + 1 :]:
            if _iou(a["xyxy"], b["xyxy"]) > 0.02:
                conflicts += 1
                score += 2
    if len(motos) >= 3:
        score += 2
    if len(persons) >= 3 and len(vehicles) >= 2:
        score += 2
    level = "高" if score >= 9 else ("中" if score >= 4 else "低")
    detail = {
        "n_person": len(persons),
        "n_car": len([b for b in boxes if b["cls"] == "car"]),
        "n_motorcycle": len(motos),
        "n_bus": len([b for b in boxes if b["cls"] == "bus"]),
        "n_truck": len([b for b in boxes if b["cls"] == "truck"]),
        "n_bicycle": len([b for b in boxes if b["cls"] == "bicycle"]),
        "n_vehicle": len(vehicles),
        "n_conflicts": conflicts,
        "score": score,
        "level": level,
    }
    return score, level, detail


def _box_center(xyxy) -> tuple[float, float]:
    return ((xyxy[0] + xyxy[2]) / 2, (xyxy[1] + xyxy[3]) / 2)


def _heading_segment(xyxy) -> tuple[tuple[float, float], tuple[float, float]]:
    """靜圖／單幀用：沿框長軸畫短箭頭，示意行駛方向（非真實航向）。"""
    x1, y1, x2, y2 = [float(v) for v in xyxy]
    cx, cy = _box_center(xyxy)
    bw, bh = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
    length = 0.4 * max(bw, bh, 24.0)
    if bh >= bw:
        return (cx, cy + 0.35 * length), (cx, cy - 0.65 * length)
    return (cx - 0.35 * length, cy), (cx + 0.65 * length, cy)


def _conflict_center_pairs(
    boxes: list[dict],
) -> list[tuple[tuple[float, float], tuple[float, float], str, set[int]]]:
    """回傳衝突／近距連線端點＋涉及 track_id（示意路徑）。"""
    persons = [b for b in boxes if b["cls"] == "person"]
    vehicles = [b for b in boxes if b["cls"] in VEHICLE_CLS]
    pairs: list[tuple[tuple[float, float], tuple[float, float], str, set[int]]] = []
    for p in persons:
        for v in vehicles:
            pa, va = p["xyxy"], v["xyxy"]
            cx1, cy1 = _box_center(pa)
            cx2, cy2 = _box_center(va)
            dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
            short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
            if _iou(pa, va) > 0.05 or dist < 0.45 * max(short, 1):
                ids = {int(x) for x in (p.get("track_id"), v.get("track_id")) if x}
                pairs.append(((cx1, cy1), (cx2, cy2), "人車", ids))
    for i, a in enumerate(vehicles):
        for b in vehicles[i + 1 :]:
            ids = {int(x) for x in (a.get("track_id"), b.get("track_id")) if x}
            if _iou(a["xyxy"], b["xyxy"]) > 0.02:
                pairs.append((_box_center(a["xyxy"]), _box_center(b["xyxy"]), "車車", ids))
            else:
                ca, cb = _box_center(a["xyxy"]), _box_center(b["xyxy"])
                dist = ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5
                short = min(
                    a["xyxy"][2] - a["xyxy"][0],
                    a["xyxy"][3] - a["xyxy"][1],
                    b["xyxy"][2] - b["xyxy"][0],
                    b["xyxy"][3] - b["xyxy"][1],
                )
                if dist < 0.55 * max(short, 1):
                    pairs.append((ca, cb, "近距", ids))
    return pairs


def _draw_traj_overlays(
    img,
    *,
    boxes: list[dict],
    trails: dict,
    trail_cls: dict,
    trail_colors: list,
    title: str,
    conflict_ids: set[int] | None = None,
    frame_size: tuple[int, int] | None = None,
) -> None:
    """影格／總圖共用：跨影格軌跡；衝突車用粗紅線＋「衝突車」標示。

    中心已離開畫面的曲線不畫（與 prune 策略一致）。
    """
    import cv2
    import numpy as np

    from web.vision_trails import (
        CONFLICT_BGR,
        CONFLICT_TRAIL_THICK,
        TRAIL_THICK,
        center_outside_frame,
        class_bgr,
        smooth_centers,
    )

    conflict_ids = set(conflict_ids or [])
    # 先從框衝突補 track_id
    for _a, _b, _k, ids in _conflict_center_pairs(boxes):
        conflict_ids |= ids

    if frame_size is None:
        fh, fw = img.shape[:2]
    else:
        fw, fh = int(frame_size[0]), int(frame_size[1])

    def _trail_drawable(pts) -> bool:
        if not pts or len(pts) < 2:
            return False
        cx, cy = pts[-1]
        return not center_outside_frame(cx, cy, fw, fh)

    # 跨影格軌跡（一般車）
    drew_track = False
    for tid, pts in trails.items():
        if not _trail_drawable(pts):
            continue
        if trail_cls.get(tid) not in VEHICLE_CLS and trail_cls.get(tid) != "person":
            continue
        if tid in conflict_ids:
            continue  # 衝突車稍後加粗畫
        col = class_bgr(trail_cls.get(tid), conflict=False)
        sm = smooth_centers(pts)
        poly = np.array([[int(round(x)), int(round(y))] for x, y in sm], dtype=np.int32)
        cv2.polylines(img, [poly], False, col, TRAIL_THICK, lineType=cv2.LINE_AA)
        x0, y0 = sm[-2]
        x1, y1 = sm[-1]
        cv2.arrowedLine(
            img,
            (int(round(x0)), int(round(y0))),
            (int(round(x1)), int(round(y1))),
            col,
            TRAIL_THICK,
            tipLength=0.35,
            line_type=cv2.LINE_AA,
        )
        cv2.circle(img, (int(round(x1)), int(round(y1))), 4, col, -1, lineType=cv2.LINE_AA)
        cv2.putText(
            img,
            f"#{tid}",
            (int(round(x1)) + 6, int(round(y1))),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            col,
            1,
            cv2.LINE_AA,
        )
        drew_track = True

    # 衝突車輛軌跡：固定紅色＋標籤；無曲線時只在車心標星
    for tid in sorted(conflict_ids):
        pts = trails.get(tid) or []
        col = CONFLICT_BGR
        if _trail_drawable(pts):
            sm = smooth_centers(pts)
            poly = np.array([[int(round(x)), int(round(y))] for x, y in sm], dtype=np.int32)
            cv2.polylines(img, [poly], False, col, CONFLICT_TRAIL_THICK, lineType=cv2.LINE_AA)
            x0, y0 = sm[-2]
            x1, y1 = sm[-1]
            cv2.arrowedLine(
                img,
                (int(round(x0)), int(round(y0))),
                (int(round(x1)), int(round(y1))),
                col,
                CONFLICT_TRAIL_THICK,
                tipLength=0.35,
                line_type=cv2.LINE_AA,
            )
            cv2.circle(img, (int(round(x1)), int(round(y1))), 5, col, -1, lineType=cv2.LINE_AA)
            cv2.putText(
                img,
                f"CONFLICT #{tid}",
                (int(round(x1)) + 6, int(round(y1)) - 4),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                col,
                2,
                cv2.LINE_AA,
            )
            drew_track = True
        else:
            box = next((b for b in boxes if int(b.get("track_id") or 0) == tid), None)
            if box:
                cx, cy = _box_center(box["xyxy"])
                cv2.drawMarker(
                    img, (int(round(cx)), int(round(cy))), col, markerType=cv2.MARKER_STAR, markerSize=18, thickness=2
                )
                cv2.putText(
                    img,
                    f"CONFLICT #{tid}",
                    (int(round(cx)) + 8, int(round(cy)) - 8),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    col,
                    2,
                    cv2.LINE_AA,
                )

    # 靜圖／單點：非衝突車方向示意
    for b in boxes:
        if b["cls"] not in VEHICLE_CLS:
            continue
        tid = int(b.get("track_id") or 0)
        if tid in conflict_ids:
            continue
        pts = trails.get(tid) or []
        if len(pts) >= 2:
            continue
        col = class_bgr(b.get("cls"))
        p0, p1 = _heading_segment(b["xyxy"])
        cv2.arrowedLine(
            img,
            (int(p0[0]), int(p0[1])),
            (int(p1[0]), int(p1[1])),
            col,
            2,
            tipLength=0.35,
        )
        lab = f"#{tid} dir" if tid else "dir"
        cv2.putText(
            img,
            lab,
            (int(p1[0]) + 3, int(p1[1])),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.4,
            col,
            1,
        )

    # 衝突／近距連線
    for a, bpt, kind, _ids in _conflict_center_pairs(boxes):
        cv2.line(
            img,
            (int(a[0]), int(a[1])),
            (int(bpt[0]), int(bpt[1])),
            (0, 0, 255),
            3,
            lineType=cv2.LINE_AA,
        )
        mx, my = int((a[0] + bpt[0]) / 2), int((a[1] + bpt[1]) / 2)
        cv2.putText(img, kind, (mx, my), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 2)

    # 衝突車框加粗
    for b in boxes:
        tid = int(b.get("track_id") or 0)
        if tid not in conflict_ids:
            continue
        x1, y1, x2, y2 = map(int, b["xyxy"])
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), 4)
        cv2.putText(
            img,
            f"衝突車 #{tid}",
            (x1, max(y1 - 10, 18)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 0, 255),
            2,
        )

    if title:
        tag = title if drew_track or conflict_ids else f"{title} (still proxy)"
        h = int(img.shape[0])
        cv2.putText(img, tag, (12, max(24, h - 14)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)


def _match_tracks(
    prev: list[dict], curr: list[dict], *, next_id: int, iou_thr: float = 0.25
) -> tuple[list[dict], int]:
    """簡易 IoU 追蹤：把上一幀框對到本幀，給 track_id。"""
    used_prev: set[int] = set()
    used_curr: set[int] = set()
    pairs: list[tuple[float, int, int]] = []
    for i, p in enumerate(prev):
        for j, c in enumerate(curr):
            if p.get("cls") != c.get("cls"):
                continue
            pairs.append((_iou(p["xyxy"], c["xyxy"]), i, j))
    pairs.sort(reverse=True)
    for iou, i, j in pairs:
        if iou < iou_thr or i in used_prev or j in used_curr:
            continue
        curr[j]["track_id"] = prev[i].get("track_id")
        used_prev.add(i)
        used_curr.add(j)
    for j, c in enumerate(curr):
        if j in used_curr:
            continue
        c["track_id"] = next_id
        next_id += 1
    return curr, next_id


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a, b, c, eps: float = 1e-6) -> bool:
    return (
        min(a[0], b[0]) - eps <= c[0] <= max(a[0], b[0]) + eps
        and min(a[1], b[1]) - eps <= c[1] <= max(a[1], b[1]) + eps
    )


def _segments_cross(p1, p2, q1, q2) -> bool:
    """兩線段是否相交（示意軌跡衝突）。"""
    o1, o2 = _orient(p1, p2, q1), _orient(p1, p2, q2)
    o3, o4 = _orient(q1, q2, p1), _orient(q1, q2, p2)
    if o1 * o2 < 0 and o3 * o4 < 0:
        return True
    if abs(o1) < 1e-6 and _on_segment(p1, p2, q1):
        return True
    if abs(o2) < 1e-6 and _on_segment(p1, p2, q2):
        return True
    if abs(o3) < 1e-6 and _on_segment(q1, q2, p1):
        return True
    if abs(o4) < 1e-6 and _on_segment(q1, q2, p2):
        return True
    return False


def _heading_deg(p0, p1) -> float:
    return math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0]))


def _angle_delta(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return d if d <= 180.0 else 360.0 - d


def _analyze_vehicle_trajectories(
    trails: dict,
    trail_cls: dict | None = None,
    boxes: list[dict] | None = None,
) -> dict:
    """用車輛軌跡幾何做車禍／建設示意分析（非鑑定）。"""
    trail_cls = trail_cls or {}
    veh: list[tuple[int, list[tuple[float, float]], str]] = []
    for tid, pts in (trails or {}).items():
        cls = trail_cls.get(tid) or ""
        # 無類別時仍納入（避免漏算）；有類別則只留載具
        if cls == "person":
            continue
        if cls and cls not in VEHICLE_CLS:
            continue
        if len(pts) < 2:
            # 單點軌跡：用框向合成短段，仍可做交會／接近示意
            if len(pts) == 1 and boxes:
                match = next(
                    (
                        b
                        for b in boxes
                        if int(b.get("track_id") or 0) == int(tid)
                        and b.get("cls") in VEHICLE_CLS
                    ),
                    None,
                )
                if not match:
                    continue
                p0, p1 = _heading_segment(match["xyxy"])
                pts = [p0, p1]
            else:
                continue
        veh.append((int(tid), [(float(x), float(y)) for x, y in pts], cls or "car"))

    n_trails = len(veh)
    long_n = 0
    turn_n = 0
    moto_n = 0
    disps: list[float] = []
    turn_ids: list[int] = []
    for tid, pts, cls in veh:
        if cls == "motorcycle":
            moto_n += 1
        x0, y0 = pts[0]
        x1, y1 = pts[-1]
        disp = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        disps.append(disp)
        if disp > 70:
            long_n += 1
        if len(pts) >= 3:
            h0 = _heading_deg(pts[0], pts[min(1, len(pts) - 1)])
            h1 = _heading_deg(pts[-2], pts[-1])
            if _angle_delta(h0, h1) >= 35:
                turn_n += 1
                turn_ids.append(tid)

    crossings = 0
    cross_pairs: list[str] = []
    conflict_ids: set[int] = set()
    approaches = 0
    for i in range(len(veh)):
        for j in range(i + 1, len(veh)):
            tid_a, pa, _ = veh[i]
            tid_b, pb, _ = veh[j]
            hit = False
            for a0, a1 in zip(pa[:-1], pa[1:]):
                for b0, b1 in zip(pb[:-1], pb[1:]):
                    if _segments_cross(a0, a1, b0, b1):
                        hit = True
                        break
                if hit:
                    break
            if hit:
                crossings += 1
                cross_pairs.append(f"#{tid_a}×#{tid_b}")
                conflict_ids.add(tid_a)
                conflict_ids.add(tid_b)
            # 起點遠、終點近 → 對向／交會接近
            d0 = ((pa[0][0] - pb[0][0]) ** 2 + (pa[0][1] - pb[0][1]) ** 2) ** 0.5
            d1 = ((pa[-1][0] - pb[-1][0]) ** 2 + (pa[-1][1] - pb[-1][1]) ** 2) ** 0.5
            if d0 > 60 and d1 < 0.55 * d0 and d1 < 120:
                approaches += 1
                # 接近僅作指標；衝突車標示以交會／框近距為準

    # 靜圖備援：用衝突連線數
    still_conflicts = 0
    if boxes:
        box_pairs = _conflict_center_pairs(boxes)
        still_conflicts = len(box_pairs)
    # 衝突車標示：優先軌跡交會（最多前 2 組）；沒有交會才用框層車車／人車一組
    primary: set[int] = set()
    for pair_str in cross_pairs[:2]:
        for part in str(pair_str).replace("#", "").split("×"):
            part = part.strip()
            if part.isdigit():
                primary.add(int(part))
    if not primary and boxes:
        for _a, _b, kind, ids in _conflict_center_pairs(boxes):
            if kind in ("車車", "人車"):
                primary |= ids
                break
    if not primary and boxes:
        bp = _conflict_center_pairs(boxes)
        if bp:
            primary |= bp[0][3]
    conflict_ids = primary

    mean_disp = sum(disps) / len(disps) if disps else 0.0
    conflict_list = sorted(conflict_ids)
    return {
        "n_vehicle_trails": n_trails,
        "n_long_trails": long_n,
        "n_turning": turn_n,
        "turning_track_ids": turn_ids,
        "n_path_crossings": crossings,
        "cross_pairs": cross_pairs[:6],
        "n_approaches": approaches,
        "n_motorcycle_trails": moto_n,
        "mean_displacement_px": round(mean_disp, 1),
        "n_still_conflict_links": still_conflicts,
        "conflict_track_ids": conflict_list,
        "conflict_vehicles": [f"#{i}" for i in conflict_list],
        "method": "trajectory_geometry",
    }


def _infra_fixes_from_traj(traj: dict, detail: dict) -> list[str]:
    """依軌跡型態給建設／設施改善建議（示意）。"""
    fixes: list[str] = []
    cross = int(traj.get("n_path_crossings") or 0)
    turns = int(traj.get("n_turning") or 0)
    appr = int(traj.get("n_approaches") or 0)
    moto = int(traj.get("n_motorcycle_trails") or 0) + int(detail.get("n_motorcycle") or 0)
    persons = int(detail.get("n_person") or 0)
    still = int(traj.get("n_still_conflict_links") or 0)

    if cross >= 1 or still >= 2:
        fixes.append("路口導流／停止線與讓路標誌檢討（軌跡交會偏多）")
    if turns >= 1 and (cross >= 1 or still >= 1 or appr >= 1):
        fixes.append("左轉保護時相或禁左轉時段（軌跡轉向＋衝突）")
    if moto >= 2 or (moto >= 1 and (cross >= 1 or turns >= 1)):
        fixes.append("機車待轉區／兩段式左轉導引彩繪")
    if appr >= 1 or int(traj.get("n_long_trails") or 0) >= 2:
        fixes.append("視距淨空與減速標線／警告標誌（長距接近）")
    if persons >= 1 and (cross >= 1 or still >= 1 or appr >= 1):
        fixes.append("行人庇護島或行人專用時相")
    if int(detail.get("n_bus") or 0) + int(detail.get("n_truck") or 0) >= 1 and cross >= 1:
        fixes.append("大型車動線與轉彎半徑檢討")
    if not fixes and (cross or turns or appr or still):
        fixes.append("現場會勘動線標線與號誌時相")
    return fixes


def _infer_vision_cause(
    best: dict,
    trails: dict,
    *,
    trail_cls: dict | None = None,
    boxes: list[dict] | None = None,
) -> dict:
    """以車輛軌跡為主、偵測框為輔，做示意事故原因與建設問題（非司法鑑定）。"""
    d = (best or {}).get("detail") or {}
    n_p = int(d.get("n_person") or 0)
    n_m = int(d.get("n_motorcycle") or 0)
    n_c = int(d.get("n_car") or 0)
    n_v = int(d.get("n_vehicle") or (n_c + n_m + int(d.get("n_bus") or 0) + int(d.get("n_truck") or 0)))
    n_conf = int(d.get("n_conflicts") or 0)
    traj = _analyze_vehicle_trajectories(trails, trail_cls=trail_cls, boxes=boxes)

    tags: list[str] = []
    if traj["n_path_crossings"] >= 1:
        tags.append("軌跡交會衝突")
    if traj["n_approaches"] >= 1:
        tags.append("對向／側向接近")
    if traj["n_turning"] >= 1:
        tags.append("轉向動線風險")
    if traj["n_motorcycle_trails"] >= 2 or n_m >= 2:
        tags.append("機車動線複雜")
    if n_conf >= 1 and n_p >= 1:
        tags.append("人車衝突／交織")
    elif n_conf >= 1 and n_v >= 2:
        tags.append("車－車近距交織")
    elif traj["n_still_conflict_links"] >= 1:
        tags.append("衝突連線示意")
    if traj["n_long_trails"] >= 2:
        tags.append("多車長距軌跡")
    if n_p >= 2:
        tags.append("行人暴露偏高")
    if not tags:
        tags.append("低衝突／持續監看")

    parts: list[str] = []
    if traj["n_vehicle_trails"] >= 1:
        parts.append(
            f"追蹤到 {traj['n_vehicle_trails']} 條車輛軌跡"
            f"（交會 {traj['n_path_crossings']}、接近 {traj['n_approaches']}、轉向 {traj['n_turning']}）"
        )
        if traj.get("cross_pairs"):
            parts.append("交會組：" + "、".join(traj["cross_pairs"]))
    if traj["n_path_crossings"] >= 1 and traj["n_turning"] >= 1:
        parts.append("轉向軌跡與他車路徑交會，示意左轉／穿越衝突")
    elif traj["n_path_crossings"] >= 1:
        parts.append("多車行駛線在畫面中相交，示意路口動線交織")
    elif traj["n_approaches"] >= 1:
        parts.append("軌跡末端明顯靠近，示意對撞或側撞風險升高")
    elif n_conf >= 1:
        parts.append("框層級近距衝突與軌跡方向一致，支持衝突判定")
    else:
        parts.append("軌跡衝突偏弱，建議持續監看")
    cause_text = "；".join(parts) + "。標籤：" + "、".join(tags)

    fixes = _infra_fixes_from_traj(traj, d)
    infra_related = bool(
        traj["n_path_crossings"]
        or traj["n_approaches"]
        or traj["n_turning"]
        or traj["n_still_conflict_links"]
        or n_conf
        or n_m >= 2
        or n_p >= 2
    )
    if infra_related:
        infra_note = (
            "依車輛軌跡幾何（交會／接近／轉向）判斷，**可能**與交通建設或設施不足有關："
            + ("；".join(fixes) if fixes else "動線與號誌需會勘")
            + "。影像軌跡不能證明「就是建設不足」，請對讀①歷史事故／EB。"
        )
    else:
        infra_note = "軌跡未見明顯交會／接近；建設缺口以①歷史事故／EB 為主，影像軌跡僅輔助。"

    return {
        "cause_tags": tags,
        "cause_text": cause_text,
        "traj": traj,
        "infra_fixes": fixes,
        "infra_gap_possible": bool(infra_related),
        "infra_note": infra_note,
        "disclaimer": "以車輛軌跡為主之代理推論｜非真實事故鑑定｜非司法結論",
    }


def _linked_improve_pack(traj_cause: dict | None = None) -> dict:
    """對讀①漏網／高風險路段，並併入軌跡導向建設建議。"""
    traj_cause = traj_cause or {}
    traj_fixes = list(traj_cause.get("infra_fixes") or [])
    try:
        b = load_bundle()
        df = b["df"]
        mid = (b.get("missed") or {}).get("segment_id")
        if mid and mid in set(df["segment_id"]):
            row = df[df["segment_id"] == mid].iloc[0]
        elif len(df):
            row = df.nlargest(1, "r").iloc[0]
        else:
            how = "；".join(traj_fixes) if traj_fixes else "現場勘查動線"
            return {
                "how_to_fix": f"依車輛軌跡建議：{how}。屬示意，非施工保證。",
                "traj_fixes": traj_fixes,
            }
        pub = row_to_public(row)
        improve = pub.get("improve") or {}
        base = improve.get("short") or improve.get("plan") or "現場勘查"
        traj_part = ("；軌跡建議：" + "、".join(traj_fixes)) if traj_fixes else ""
        return {
            "segment_id": pub.get("segment_id") or pub.get("id"),
            "name": pub.get("name") or pub.get("place_label"),
            "reasons_text": pub.get("reasons_text") or "",
            "improve_short": improve.get("short") or "",
            "improve_plan": improve.get("plan") or "",
            "r": pub.get("r"),
            "traj_fixes": traj_fixes,
            "how_to_fix": (
                f"建議優先檢討：{base}{traj_part}。"
                "以車輛軌跡＋①排序為決策原型，非施工保證。"
            ),
        }
    except Exception:
        how = "；".join(traj_fixes) if traj_fixes else "現場勘查"
        return {"how_to_fix": f"依車輛軌跡建議：{how}", "traj_fixes": traj_fixes}


def _parse_youtube_id(url: str) -> str | None:
    u = (url or "").strip()
    if not u:
        return None
    m = re.search(
        r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|embed/|shorts/|live/)|youtube\.com/.*[?&]v=)([A-Za-z0-9_-]{6,})",
        u,
    )
    return m.group(1) if m else None


def _advice_for_level(level: str) -> str:
    if level == "高":
        return "建議模擬通報警局／救援（只寫 log，非真 110）。"
    if level == "中":
        return "建議加強監看；可模擬通報備查（非真 110）。"
    return "持續監看即可。"


def _build_alert_draft(best: dict, *, source: str, place: str = "", youtube_url: str = "") -> str:
    d = (best or {}).get("detail") or {}
    level = (best or {}).get("level") or "中"
    score = (best or {}).get("score")
    return "\n".join(
        [
            "【模擬通報稿｜非真 110】",
            f"等級：{level}（代理分數 {score}）",
            f"地點：{place or '上傳／連結分析（示意）'}",
            "規則：人車衝突每次 +3；分數≥9→高｜4–8→中｜<4→低",
            (
                f"現況：行人 {d.get('n_person', 0)}、汽車 {d.get('n_car', 0)}、"
                f"機車 {d.get('n_motorcycle', 0)}、衝突 {d.get('n_conflicts', 0)}"
            ),
            f"來源：{source}" + (f"｜{youtube_url}" if youtube_url else ""),
            f"建議：{_advice_for_level(level)}",
            f"時間：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S')}",
        ]
    )


def _sample_frames_from_path(
    path: Path, *, max_frames: int = 10, max_sec: float | None = None
) -> list[tuple[object, float | None]]:
    """回傳 [(bgr_frame, t_sec|None), ...]。"""
    import cv2

    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".bmp", ".webp"}:
        im = cv2.imread(str(path))
        return [(im, 0.0)] if im is not None else []

    cap = cv2.VideoCapture(str(path))
    out: list[tuple[object, float | None]] = []
    try:
        if not cap.isOpened():
            return []
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0) or 25.0
        last = max(n - 1, 0)
        if max_sec is not None and max_sec > 0 and fps > 0:
            last = min(last, int(max_sec * fps))
        take = int(max(1, min(max_frames, (last + 1) if n > 0 else max_frames)))
        if n <= 0:
            for i in range(take):
                ok, fr = cap.read()
                if not ok:
                    break
                t = i / fps
                if max_sec is not None and t > max_sec:
                    break
                out.append((fr, round(t, 2)))
            return out
        idxs = np.unique(np.linspace(0, max(last, 0), num=take, dtype=int))
        for i in idxs:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
            ok, fr = cap.read()
            if ok:
                out.append((fr, round(float(i) / fps, 2)))
    finally:
        cap.release()
    return out


def _ensure_ffmpeg_exe() -> Path | None:
    """提供 yt-dlp 可用的 ffmpeg 可執行檔路徑（優先 imageio-ffmpeg）。"""
    import os
    import shutil

    try:
        import imageio_ffmpeg

        src = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        which = shutil.which("ffmpeg")
        src = Path(which) if which else None
    if not src or not src.exists():
        return None
    # yt-dlp 在 Windows 常要求目錄內有名為 ffmpeg.exe 的檔
    shim_dir = ROOT / "raw" / "vision_demo" / "_ffmpeg_shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    try:
        if not shim.exists() or shim.stat().st_size != src.stat().st_size:
            shim.unlink(missing_ok=True)
            try:
                os.link(src, shim)
            except OSError:
                try:
                    os.symlink(src, shim)
                except OSError:
                    shutil.copy2(src, shim)
        return shim
    except Exception:
        return src


def _download_youtube_clip(video_id: str, dest: Path, *, max_sec: int = 35) -> Path:
    """下載 YouTube 影片供 YOLO 抽幀（需外網＋yt-dlp；合併影音需 ffmpeg）。"""
    try:
        import yt_dlp
    except Exception as e:
        raise HTTPException(503, f"未安裝 yt-dlp，無法抓 YouTube：{e}") from e

    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://www.youtube.com/watch?v={video_id}"
    stem = dest.with_suffix("")
    tmp_tmpl = str(stem) + ".%(ext)s"
    for p in dest.parent.glob(stem.name + ".*"):
        if p != dest:
            p.unlink(missing_ok=True)

    ffmpeg_exe = _ensure_ffmpeg_exe()
    if not ffmpeg_exe:
        raise HTTPException(
            503,
            "YouTube 分析需要 ffmpeg（本機未找到）。請執行 pip install imageio-ffmpeg，或改用「上傳本機檔」。",
        )

    # ffmpeg_location：給目錄（內含 ffmpeg.exe）較穩
    ffmpeg_loc = str(ffmpeg_exe.parent)
    base_opts = {
        "outtmpl": tmp_tmpl,
        "format": "bv*[height<=480]+ba/b[height<=480]/b",
        "merge_output_format": "mp4",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "ffmpeg_location": ffmpeg_loc,
        "retries": 3,
    }

    errors: list[str] = []
    # 直接抓片（不強制 download_ranges，避免部分環境誤判無 ffmpeg）
    try:
        with yt_dlp.YoutubeDL(dict(base_opts)) as ydl:
            ydl.download([url])
    except Exception as e:
        errors.append(str(e))
        raise HTTPException(
            502,
            "YouTube 下載失敗（常見原因：外網／ffmpeg／影片地區限制）。"
            f"細節：{errors[0][:220]}。"
            "請改上傳本機短片最穩。",
        ) from e

    if dest.exists() and dest.stat().st_size > 20_000:
        out = dest
    else:
        cands = sorted(
            [p for p in dest.parent.glob(stem.name + ".*") if p.suffix.lower() in {".mp4", ".mkv", ".webm"}],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        if not cands:
            raise HTTPException(502, "YouTube 下載後找不到可用影片檔；請改上傳本機檔。")
        found = cands[0]
        if found != dest:
            found.replace(dest)
        out = dest

    # 用 ffmpeg 裁前 N 秒，加快後續 YOLO（失敗則仍用完整檔）
    try:
        import subprocess

        trimmed = dest.with_name(dest.stem + f"_t{int(max_sec)}.mp4")
        cmd = [
            str(ffmpeg_exe),
            "-y",
            "-ss",
            "0",
            "-i",
            str(out),
            "-t",
            str(max(8, int(max_sec))),
            "-c",
            "copy",
            str(trimmed),
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        if trimmed.exists() and trimmed.stat().st_size > 10_000:
            out.unlink(missing_ok=True)
            trimmed.replace(dest)
            return dest
    except Exception:
        pass
    return out


def _download_image_url(url: str, dest: Path) -> Path:
    import requests

    try:
        r = requests.get(url, timeout=25, headers={"User-Agent": "RiskVisionDemo/1.0"})
        r.raise_for_status()
    except Exception as e:
        raise HTTPException(502, f"圖片網址下載失敗：{e}") from e
    ctype = (r.headers.get("content-type") or "").lower()
    if "image" not in ctype and not any(url.lower().endswith(x) for x in (".jpg", ".jpeg", ".png", ".webp", ".bmp")):
        raise HTTPException(400, "網址不是可辨識的圖片")
    dest.write_bytes(r.content)
    if dest.stat().st_size < 32:
        raise HTTPException(400, "圖片內容過短")
    return dest


def _yolo_analyze_frames(
    frame_items: list[tuple[object, float | None]],
    *,
    source: str,
    place: str = "",
    youtube_url: str = "",
) -> dict:
    try:
        import cv2
        from ultralytics import YOLO
    except Exception as e:
        raise HTTPException(503, f"YOLO／OpenCV 不可用：{e}") from e

    if not frame_items:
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
    batch = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    colors = {
        "person": (40, 180, 40),
        "bicycle": (180, 180, 40),
        "car": (40, 40, 220),
        "motorcycle": (220, 140, 40),
        "bus": (200, 80, 200),
        "truck": (80, 80, 180),
    }
    trail_colors = [
        (0, 200, 255),
        (255, 120, 0),
        (180, 0, 255),
        (0, 255, 120),
        (255, 0, 120),
        (120, 255, 255),
    ]
    prev_boxes: list[dict] = []
    best_boxes: list[dict] = []
    next_tid = 1
    trails: dict[int, list[tuple[float, float]]] = {}  # track_id → centers（僅在場）
    trail_cls: dict[int, str] = {}
    trails_archive: dict[int, list[tuple[float, float]]] = {}  # 離場封存（原因分析）
    speed_hist: dict[int, list[float]] = {}
    trail_len_at_mid: dict[int, int] = {}
    mid_i = max(1, len(frame_items) // 2) if len(frame_items) >= 4 else None
    prev_t_sec: float | None = None
    from web.vision_trails import (
        center_outside_frame,
        pixel_speed,
        prune_trails_left_frame,
        road_pixel_grid,
        smooth_speed,
    )

    for i, (fr, t_sec) in enumerate(frame_items):
        if fr is None:
            continue
        res = model.predict(fr, verbose=False, conf=0.25)[0]
        boxes = []
        if res.boxes is not None:
            for box in res.boxes:
                cls_id = int(box.cls.item())
                name = CLS.get(cls_id)
                if not name:
                    continue
                boxes.append(
                    {
                        "cls": name,
                        "conf": float(box.conf.item()),
                        "xyxy": [float(x) for x in box.xyxy[0].tolist()],
                    }
                )
        from web.vision_trails import dedupe_boxes

        boxes = dedupe_boxes(boxes)
        boxes, next_tid = _match_tracks(
            prev_boxes, boxes, next_id=next_tid, iou_thr=0.15
        )
        prev_boxes = boxes
        h, w = fr.shape[:2]
        cur_t = float(t_sec) if t_sec is not None else float(i)
        dt = 0.35 if prev_t_sec is None else max(0.05, min(abs(cur_t - prev_t_sec), 2.0))
        prev_t_sec = cur_t
        active_ids: set[int] = set()
        for b in boxes:
            tid = int(b.get("track_id") or 0)
            if tid <= 0:
                continue
            active_ids.add(tid)
            cx, cy = _box_center(b["xyxy"])
            if center_outside_frame(cx, cy, w, h):
                if tid in trails:
                    trails_archive[tid] = list(trails.get(tid) or [])
                    trails.pop(tid, None)
                    trail_cls.pop(tid, None)
                    speed_hist.pop(tid, None)
                continue
            pts = trails.get(tid) or []
            if pts:
                sp = pixel_speed(pts[-1][0], pts[-1][1], cx, cy, dt)
            else:
                sp = 0.0
            hist = speed_hist.setdefault(tid, [])
            sm = smooth_speed(hist, sp, maxlen=5)
            b["speed_px_s"] = round(sp, 1)
            b["speed_smooth_px_s"] = round(sm, 1)
            trails.setdefault(tid, []).append((cx, cy))
            trail_cls[tid] = b["cls"]

        # 僅當「最後中心點已離開畫面」才刪曲線（抽幀稀時，漏檢≠離場）
        prune_trails_left_frame(
            trails,
            trail_cls,
            width=w,
            height=h,
            archive=trails_archive,
        )
        # 影格繪圖：只畫本幀仍在場的車，避免幽靈線；總分析仍保留 trails
        draw_trails = {
            tid: pts
            for tid, pts in trails.items()
            if tid in active_ids and pts
        }

        if mid_i is not None and i + 1 == mid_i:
            trail_len_at_mid = {tid: len(pts) for tid, pts in trails.items()}

        score, level, detail = _score_detections(boxes)
        annotated = fr.copy()
        h, w = annotated.shape[:2]
        persons = [b for b in boxes if b["cls"] == "person"]
        vehicles = [b for b in boxes if b["cls"] in VEHICLE_CLS]
        accident_boxes = []
        for p in persons:
            for v in vehicles:
                pa, va = p["xyxy"], v["xyxy"]
                if _iou(pa, va) > 0.05:
                    accident_boxes.append(
                        [min(pa[0], va[0]), min(pa[1], va[1]), max(pa[2], va[2]), max(pa[3], va[3])]
                    )
                else:
                    cx1, cy1 = _box_center(pa)
                    cx2, cy2 = _box_center(va)
                    dist = ((cx1 - cx2) ** 2 + (cy1 - cy2) ** 2) ** 0.5
                    short = min(pa[2] - pa[0], pa[3] - pa[1], va[2] - va[0], va[3] - va[1])
                    if dist < 0.4 * max(short, 1):
                        accident_boxes.append(
                            [min(pa[0], va[0]), min(pa[1], va[1]), max(pa[2], va[2]), max(pa[3], va[3])]
                        )

        frame_conflict: set[int] = set()
        for _a, _b, _k, ids in _conflict_center_pairs(boxes):
            frame_conflict |= ids
        # 行駛線／衝突車粗紅標示（本幀在場＋中心仍在畫面內）
        _draw_traj_overlays(
            annotated,
            boxes=boxes,
            trails=draw_trails,
            trail_cls=trail_cls,
            trail_colors=trail_colors,
            title="",
            conflict_ids=frame_conflict,
            frame_size=(w, h),
        )

        for b in boxes:
            x1, y1, x2, y2 = (int(round(v)) for v in b["xyxy"])
            tid = int(b.get("track_id") or 0)
            is_conf = tid in frame_conflict
            from web.vision_trails import CONFLICT_THICK, BOX_THICK, class_bgr as _cls_bgr

            c = _cls_bgr(b["cls"], conflict=is_conf)
            lab = CLS_ZH.get(b["cls"], b["cls"])
            if tid:
                lab = f"#{tid} {lab}"
            if is_conf:
                lab = f"衝突車 {lab}"
            sp = float(b.get("speed_smooth_px_s") or b.get("speed_px_s") or 0)
            if sp > 0:
                lab = f"{lab} {sp:.0f}px/s"
            conf = b.get("conf")
            if conf is not None:
                lab = f"{lab} {conf:.2f}"
            cv2.rectangle(annotated, (x1, y1), (x2, y2), c, CONFLICT_THICK if is_conf else BOX_THICK)
            cv2.putText(
                annotated,
                lab,
                (x1, max(y1 - 6, 14)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55 if is_conf else 0.5,
                c,
                2,
            )
        for ab in accident_boxes:
            x1, y1, x2, y2 = map(int, ab)
            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 0, 255), 3)
            cv2.putText(
                annotated,
                "衝突／事故",
                (x1, max(y1 - 8, 16)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (0, 0, 255),
                2,
            )

        # 指標 HUD
        hud = (
            f"L{level} S{score} P{detail['n_person']} C{detail['n_car']} "
            f"M{detail['n_motorcycle']} V{detail.get('n_vehicle', 0)} X{detail['n_conflicts']}"
        )
        cv2.rectangle(annotated, (8, 8), (min(w - 8, 8 + 11 * len(hud)), 36), (0, 0, 0), -1)
        cv2.putText(annotated, hud, (14, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

        out_name = f"upload_{batch}_{i}.jpg"
        cv2.imwrite(str(out_dir / out_name), annotated)
        advice = _advice_for_level(level)
        item = {
            "frame": i,
            "t_sec": t_sec,
            "level": level,
            "score": score,
            "detail": detail,
            "n_accident_boxes": len(accident_boxes),
            "n_tracks": len({b.get("track_id") for b in boxes if b.get("track_id")}),
            "image": f"/media-yolo/{out_name}",
            "report": (
                f"風險{level}（分數 {score}）：行人 {detail['n_person']}、汽車 {detail['n_car']}、"
                f"機車 {detail['n_motorcycle']}、衝突 {detail['n_conflicts']}。{advice}"
            ),
            "advice": advice,
        }
        results.append(item)
        if best is None or score > best["score"]:
            best = item
            best_boxes = list(boxes)

    if not results:
        raise HTTPException(400, "沒有可分析的影格")

    # 原因分析：在場＋離場封存；繪圖只畫在場曲線
    cause_trails = {**trails_archive, **trails}
    cause_cls = {**{tid: trail_cls.get(tid) or "car" for tid in trails_archive}, **trail_cls}
    cause = _infer_vision_cause(
        best, cause_trails, trail_cls=cause_cls, boxes=best_boxes or prev_boxes
    )
    if isinstance(cause.get("traj"), dict):
        cause["traj"]["n_active_trails"] = len(trails)
        cause["traj"]["n_exited_trails"] = len(trails_archive)
        cause["traj"]["trail_policy"] = "中心離開畫面即刪除曲線｜離場軌跡封存供原因分析"
    conflict_ids = set((cause.get("traj") or {}).get("conflict_track_ids") or [])

    # 軌跡總圖（衝突車粗紅標示；離場曲線不畫）
    traj_image = None
    if not best_boxes:
        best_boxes = list(prev_boxes)
    try:
        import cv2

        idx = min(len(frame_items) - 1, int((best or {}).get("frame") or 0))
        base = frame_items[idx][0]
        if base is not None:
            canvas = base.copy()
            bh, bw = canvas.shape[:2]
            # 馬路像素格（對標用）
            grid = road_pixel_grid(best_boxes, width=bw, height=bh)
            road_top = int(grid.get("road_top") or bh * 0.28)
            cv2.rectangle(canvas, (0, road_top), (bw - 1, bh - 1), (180, 180, 80), 1)
            for cell in grid.get("cells") or []:
                x0, y0, x1, y1 = int(cell["x0"]), int(cell["y0"]), int(cell["x1"]), int(cell["y1"])
                cv2.rectangle(canvas, (x0, y0), (x1, y1), (160, 160, 160), 1)
                if cell.get("n"):
                    cv2.putText(
                        canvas,
                        f"{cell['id']}:{int(cell.get('mean_speed_px_s') or 0)}",
                        (x0 + 3, y0 + 14),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.35,
                        (0, 220, 255),
                        1,
                        cv2.LINE_AA,
                    )
            _draw_traj_overlays(
                canvas,
                boxes=best_boxes,
                trails=trails,
                trail_cls=trail_cls,
                trail_colors=trail_colors,
                title="vehicle trajectories",
                conflict_ids=conflict_ids,
                frame_size=(bw, bh),
            )
            traj_name = f"upload_{batch}_traj.jpg"
            cv2.imwrite(str(out_dir / traj_name), canvas)
            traj_image = f"/media-yolo/{traj_name}"
    except Exception:
        traj_image = None
    pixel_grid_out = road_pixel_grid(best_boxes or prev_boxes, width=w, height=h) if best_boxes or prev_boxes else None
    speed_rows = sorted(
        [
            {
                "track_id": int(b.get("track_id") or 0),
                "cls_zh": CLS_ZH.get(b.get("cls") or "", b.get("cls") or ""),
                "speed_px_s": float(b.get("speed_smooth_px_s") or b.get("speed_px_s") or 0),
                "grid_cell": b.get("grid_cell") or "—",
            }
            for b in (best_boxes or [])
            if b.get("track_id")
        ],
        key=lambda x: -x["speed_px_s"],
    )

    # 事故前／後軌跡對比（≥4 影格時切半；衝突車標示）
    before_after = None
    if mid_i is not None and frame_items:
        try:
            import cv2

            trails_before = {
                tid: pts[: trail_len_at_mid.get(tid, 0)]
                for tid, pts in trails.items()
                if trail_len_at_mid.get(tid, 0) >= 2
            }
            trails_after = {
                tid: pts[trail_len_at_mid.get(tid, 0) :]
                for tid, pts in trails.items()
                if len(pts) - trail_len_at_mid.get(tid, 0) >= 2
            }
            cause_b = _infer_vision_cause(
                best, trails_before, trail_cls=trail_cls, boxes=best_boxes
            )
            cause_a = _infer_vision_cause(
                best, trails_after, trail_cls=trail_cls, boxes=best_boxes
            )
            cids_b = set((cause_b.get("traj") or {}).get("conflict_track_ids") or [])
            cids_a = set((cause_a.get("traj") or {}).get("conflict_track_ids") or [])
            # 兩側都標出「全片衝突車」，方便前後對照
            cids_all = conflict_ids | cids_b | cids_a

            def _phase_canvas(frame_idx: int, tr: dict, cids: set[int], label: str) -> str | None:
                fr = frame_items[min(frame_idx, len(frame_items) - 1)][0]
                if fr is None:
                    return None
                canvas = fr.copy()
                _draw_traj_overlays(
                    canvas,
                    boxes=best_boxes,
                    trails=tr,
                    trail_cls=trail_cls,
                    trail_colors=trail_colors,
                    title=label,
                    conflict_ids=cids,
                )
                name = f"upload_{batch}_{label}.jpg"
                cv2.imwrite(str(out_dir / name), canvas)
                return f"/media-yolo/{name}"

            before_img = _phase_canvas(0, trails_before, cids_all, "before")
            after_img = _phase_canvas(len(frame_items) - 1, trails_after, cids_all, "after")
            compare_image = None
            if before_img and after_img:
                compare_image = _stitch_before_after(
                    out_dir / Path(before_img).name,
                    out_dir / Path(after_img).name,
                    out_name=f"upload_{batch}_before_after.jpg",
                )
            before_after = {
                "before": {
                    "label": "事故前",
                    "trajectory_image": before_img,
                    "traj": cause_b.get("traj"),
                    "conflict_vehicles": (cause_b.get("traj") or {}).get("conflict_vehicles")
                    or [f"#{i}" for i in sorted(cids_all)],
                    "n_frames": mid_i,
                },
                "after": {
                    "label": "事故後",
                    "trajectory_image": after_img,
                    "traj": cause_a.get("traj"),
                    "conflict_vehicles": (cause_a.get("traj") or {}).get("conflict_vehicles")
                    or [f"#{i}" for i in sorted(cids_all)],
                    "n_frames": len(frame_items) - mid_i,
                },
                "compare_image": compare_image,
                "conflict_vehicles": [f"#{i}" for i in sorted(cids_all)],
                "note": "同片前半＝事故前、後半＝事故後（示意切分）；粗紅＝衝突車",
            }
        except Exception:
            before_after = None

    linked = _linked_improve_pack(cause)
    levels = [r["level"] for r in results]
    traj = cause.get("traj") or {}
    summary = (
        f"來源「{source}」共 {len(results)} 影格；最高風險 {best['level']}（分數 {best['score']}）。"
        f"軌跡交會 {traj.get('n_path_crossings', 0)}／接近 {traj.get('n_approaches', 0)}／轉向 {traj.get('n_turning', 0)}。"
        f"示意原因：{cause.get('cause_text')}。"
        f"{_advice_for_level(best['level'])}"
    )
    alert_draft = _build_alert_draft(best, source=source, place=place, youtube_url=youtube_url)
    if cause.get("cause_text"):
        alert_draft += f"\n軌跡事故分析：{cause['cause_text']}"
    if cause.get("infra_fixes"):
        alert_draft += "\n軌跡建設建議：" + "、".join(cause["infra_fixes"])
    if linked.get("how_to_fix"):
        alert_draft += f"\n對讀①改善：{linked['how_to_fix']}"

    return {
        "ok": True,
        "source": source,
        "place": place or "上傳／連結分析（示意）",
        "youtube_url": youtube_url,
        "n_frames": len(results),
        "best": best,
        "frames": results,
        "trajectory_image": traj_image,
        "n_tracks": len(trails),
        "pixel_grid": pixel_grid_out,
        "speeds": speed_rows,
        "speed_unit": "px/s",
        "speed_note": "像素速度｜馬路像素格對標｜無地面座標｜非 km/h",
        "conflict_vehicles": (traj.get("conflict_vehicles") or [f"#{i}" for i in sorted(conflict_ids)]),
        "before_after": before_after,
        "cause": cause,
        "linked_improve": linked,
        "level_counts": {
            "高": levels.count("高"),
            "中": levels.count("中"),
            "低": levels.count("低"),
        },
        "summary": summary,
        "alert_draft": alert_draft,
        "rules": RULES,
        "legend": {
            "行人": "綠框",
            "汽車": "紅框",
            "機車": "橙框",
            "公車／卡車／腳踏車": "紫／藍／黃框",
            "衝突車": "粗紅框＋粗紅軌跡＋CONFLICT 標籤",
            "衝突連線": "紅線（人車／車車／近距）",
            "行駛線": "彩色＝一般車；粗紅＝衝突車；前／後對比見 before_after",
            "HUD": "L等級 S分數 P行人 C汽車 M機車 V載具 X衝突",
        },
        "disclaimer": (
            "延伸 demo｜代理規則｜軌跡為抽幀追蹤示意｜原因／建設缺口為輔助推論，"
            "非真實事故鑑定／非司法結論／非真 110"
        ),
    }


_SOURCE_REPORT_CACHE: dict[str, dict] = {}
_BEFORE_AFTER_CACHE: dict[str, dict] = {}


def _stitch_before_after(path_before: Path, path_after: Path, *, out_name: str) -> str | None:
    """左右拼接事故前／後軌跡圖。"""
    try:
        import cv2
        import numpy as np

        a = cv2.imread(str(path_before))
        b = cv2.imread(str(path_after))
        if a is None or b is None:
            return None
        ha, wa = a.shape[:2]
        hb, wb = b.shape[:2]
        h = max(ha, hb)
        scale_a = h / ha
        scale_b = h / hb
        a2 = cv2.resize(a, (int(wa * scale_a), h))
        b2 = cv2.resize(b, (int(wb * scale_b), h))
        gap = np.full((h, 12, 3), 30, dtype=a2.dtype)
        canvas = np.concatenate([a2, gap, b2], axis=1)
        cv2.putText(canvas, "BEFORE", (16, 36), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        cv2.putText(
            canvas,
            "AFTER",
            (a2.shape[1] + 28, 36),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (0, 255, 255),
            2,
        )
        out_dir = FEAT / "yolo_annotated"
        out_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_dir / out_name), canvas)
        return f"/media-yolo/{out_name}"
    except Exception:
        return None


def _analyze_clip_file(path: Path, *, source: str, place: str) -> dict:
    frames = _sample_frames_from_path(path, max_frames=8)
    return _yolo_analyze_frames(frames, source=source, place=place)


def _build_before_after_from_clips(*, place: str = "") -> dict:
    """用事故前／後裁切片產對比軌跡（衝突車標示）。"""
    before_p = ROOT / "raw" / "vision_demo" / "clip_before.mp4"
    after_p = ROOT / "raw" / "vision_demo" / "clip_after.mp4"
    if not before_p.exists() or not after_p.exists():
        raise HTTPException(404, "找不到事故前／後裁切影片")
    cache_key = f"v4:{before_p.stat().st_mtime}:{after_p.stat().st_mtime}"
    if cache_key in _BEFORE_AFTER_CACHE:
        return _BEFORE_AFTER_CACHE[cache_key]
    place = place or "事故前／後對比（示意）"
    before = _analyze_clip_file(before_p, source="clip_before", place=place)
    after = _analyze_clip_file(after_p, source="clip_after", place=place)
    conf_b = set((before.get("cause") or {}).get("traj", {}).get("conflict_track_ids") or [])
    conf_a = set((after.get("cause") or {}).get("traj", {}).get("conflict_track_ids") or [])
    # 標籤用字串（兩段片 track_id 不共用）
    conf_labels = []
    for i in sorted(conf_b):
        conf_labels.append(f"前#{i}")
    for i in sorted(conf_a):
        conf_labels.append(f"後#{i}")
    compare = None
    if before.get("trajectory_image") and after.get("trajectory_image"):
        compare = _stitch_before_after(
            FEAT / "yolo_annotated" / Path(before["trajectory_image"]).name,
            FEAT / "yolo_annotated" / Path(after["trajectory_image"]).name,
            out_name=f"compare_before_after_{uuid.uuid4().hex[:6]}.jpg",
        )
    pack = {
        "ok": True,
        "before": {
            "label": "事故前",
            "trajectory_image": before.get("trajectory_image"),
            "traj": (before.get("cause") or {}).get("traj"),
            "conflict_vehicles": before.get("conflict_vehicles")
            or [f"#{i}" for i in sorted(conf_b)],
            "best": before.get("best"),
            "cause_text": (before.get("cause") or {}).get("cause_text"),
        },
        "after": {
            "label": "事故後",
            "trajectory_image": after.get("trajectory_image"),
            "traj": (after.get("cause") or {}).get("traj"),
            "conflict_vehicles": after.get("conflict_vehicles")
            or [f"#{i}" for i in sorted(conf_a)],
            "best": after.get("best"),
            "cause_text": (after.get("cause") or {}).get("cause_text"),
        },
        "compare_image": compare,
        "conflict_vehicles": conf_labels,
        "note": "左＝事故前、右＝事故後；粗紅軌跡／框＝衝突車（兩段片 track_id 各自編號）",
        "place": place,
    }
    _BEFORE_AFTER_CACHE[cache_key] = pack
    return pack


def _url_to_local_media(url: str) -> Path | None:
    if not url:
        return None
    name = Path(str(url).split("?")[0]).name
    if not name:
        return None
    u = str(url)
    if "/media-yolo/" in u or name.startswith(("yt_", "clip_", "upload_")):
        p = FEAT / "yolo_annotated" / name
        if p.exists():
            return p
    p2 = ROOT / "raw" / "vision_demo" / name
    if p2.exists():
        return p2
    p3 = FEAT / "yolo_annotated" / name
    return p3 if p3.exists() else None


def _demo_by_level(level: str) -> dict:
    for d in YT_DEMOS:
        if d.get("level") == level:
            return d
    return dict(YT_DEMOS[1])


@app.get("/api/vision/source-report")
def vision_source_report(mode: str = "yt", level: str = "中"):
    """三種來源共用：軌跡圖＋事故分析／建設對讀（可快取）。"""
    mode = (mode or "yt").strip().lower()
    level = (level or "中").strip()
    if mode not in ("yt", "local", "upload"):
        raise HTTPException(400, "mode 須為 yt／local／upload")

    demo = _demo_by_level(level if mode == "yt" else "高")
    place = demo.get("place") or "示範路口"
    media: Path | None = None
    source = mode

    if mode == "yt":
        # 優先外網原片鏡像（_yt_raw），才會真的對「外網資料」重跑 YOLO／軌跡；
        # 舊版吃 *_ann.mp4 等於重算已標註片，畫面幾乎不變、也易被誤認「沒有圖」。
        key = demo.get("key") or "sev_mid"
        raw_name = {"sev_high": "sev_high.mp4", "sev_mid": "sev_mid.mp4", "sev_low": "sev_low.mp4"}.get(
            key, "sev_mid.mp4"
        )
        raw_cand = ROOT / "raw" / "vision_demo" / "_yt_raw" / raw_name
        if raw_cand.exists():
            media = raw_cand
        else:
            for name in (f"yt_{key}_ann.mp4", f"yt_{key}_still.jpg"):
                cand = FEAT / "yolo_annotated" / name
                if cand.exists():
                    media = cand
                    break
        source = f"youtube_demo_{key}"
    elif mode == "local":
        place = "本地模擬｜事故中裁切"
        for cand in (
            ROOT / "raw" / "vision_demo" / "clip_accident.mp4",
            FEAT / "yolo_annotated" / "yt_sev_high_ann.mp4",
            FEAT / "yolo_annotated" / "clip_accident_still.jpg",
        ):
            if cand.exists():
                media = cand
                break
        # 帶入 clips_meta 地點（若有）
        if CLIPS_META.exists():
            try:
                cm = json.loads(CLIPS_META.read_text(encoding="utf-8"))
                place = cm.get("place") or place
            except Exception:
                pass
        source = "local_clip_accident"
        level = "高"
    else:
        raise HTTPException(400, "upload 請改走 /api/vision/analyze")

    if media is None or not media.exists():
        raise HTTPException(404, f"找不到 {mode} 示範媒體")

    cache_key = f"v3raw:{mode}:{level}:{media}:{int(media.stat().st_mtime)}"
    if cache_key in _SOURCE_REPORT_CACHE:
        return _SOURCE_REPORT_CACHE[cache_key]

    max_frames = 10 if media.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".webm"} else 1
    frames = _sample_frames_from_path(media, max_frames=max_frames)
    pack = _yolo_analyze_frames(frames, source=source, place=place, youtube_url=demo.get("url") or "")

    # 保留軌跡推導的 cause_text；示範片文案放 narrative
    cause = dict(pack.get("cause") or {})
    if demo.get("cause"):
        cause["narrative"] = demo.get("cause")
    tags = list(cause.get("cause_tags") or [])
    for t in demo.get("cause_tags") or []:
        if t not in tags:
            tags.append(t)
    if tags:
        cause["cause_tags"] = tags
    # 若軌跡已給建設建議，示範中高風險不再覆蓋 infra_note
    if level in ("高", "中") and not cause.get("infra_fixes"):
        cause["infra_gap_possible"] = True
        cause["infra_note"] = (
            "示範事故情境下，**可能**與路口設施／動線設計不足有關；"
            "請以車輛軌跡交會／接近為主，並對讀①路段卡原因與工法。"
        )
    pack["cause"] = cause
    pack["linked_improve"] = _linked_improve_pack(cause)
    pack["mode"] = mode
    pack["demo_level"] = level
    if media.parent == FEAT / "yolo_annotated":
        pack["source_media"] = f"/media-yolo/{media.name}"
    elif media.parent.name == "_yt_raw":
        pack["source_media"] = f"/media/_yt_raw/{media.name}"
    else:
        pack["source_media"] = f"/media/{media.name}"
    pack["source_is_raw"] = media.parent.name == "_yt_raw"

    # 風險列表面對齊示範等級（畫面仍用 YOLO 峰值）
    if demo.get("detail") and mode == "yt":
        pack["demo_detail"] = demo.get("detail")
        pack["demo_score"] = demo.get("score")

    # 本地／嚴重示範：附事故前／後裁切對比軌跡
    if mode == "local" or (mode == "yt" and level == "高"):
        try:
            ba = _build_before_after_from_clips(place=place)
            pack["before_after"] = ba
            if not pack.get("conflict_vehicles") and ba.get("conflict_vehicles"):
                pack["conflict_vehicles"] = ba.get("conflict_vehicles")
        except Exception:
            pass

    _SOURCE_REPORT_CACHE[cache_key] = pack
    return pack


@app.get("/api/vision/before-after-traj")
def vision_before_after_traj():
    """事故前／後軌跡對比圖（衝突車粗紅標示）。"""
    place = "事故前／後對比（示意）"
    if CLIPS_META.exists():
        try:
            place = json.loads(CLIPS_META.read_text(encoding="utf-8")).get("place") or place
        except Exception:
            pass
    return _build_before_after_from_clips(place=place)


class LiveStartIn(BaseModel):
    source: str = "live"
    place: str = ""


class LiveRtspIn(BaseModel):
    session_id: str
    url: str = Field(..., description="rtsp:// 或 /media/xxx.mp4 本機模擬")


@app.post("/api/vision/live/start")
def vision_live_start(body: LiveStartIn = LiveStartIn()):
    """建立即時分析 session。"""
    from web import vision_live as vl

    sess = vl.create_session(source=(body.source or "live"), place=(body.place or ""))
    return {
        "ok": True,
        "session_id": sess.session_id,
        "source": sess.source,
        "place": sess.place,
        "hint": "以約 4 FPS 送幀；伺服器回座標／軌跡 JSON，由瀏覽器畫框",
    }


@app.post("/api/vision/live/stop")
def vision_live_stop(session_id: str = Query(...)):
    from web import vision_live as vl

    ok = vl.stop_session(session_id)
    if not ok:
        raise HTTPException(404, "session 不存在或已停止")
    return {"ok": True}


@app.get("/api/vision/live/status")
def vision_live_status(session_id: str = Query(...)):
    from web import vision_live as vl
    import time as _time

    sess = vl.get_session(session_id)
    if not sess:
        raise HTTPException(404, "session 不存在")
    # 前端輪詢視為活躍（長時監看不因閒置立刻斷）
    sess.last_active = _time.time()
    return {
        "ok": True,
        "session_id": sess.session_id,
        "source": sess.source,
        "frame": sess.frame_i,
        "n_conflict_events": len(sess.conflict_events),
        "rtsp_active": sess.rtsp_active,
        "rtsp_error": sess.rtsp_error,
        "watch_mode": sess.watch_mode,
        "watch_alert_count": sess.watch_alert_count,
        "last_alert": sess.last_alert or None,
        "youtube_url": sess.youtube_url or "",
        "last_result": sess.last_result or None,
    }


@app.post("/api/vision/live/frame")
async def vision_live_frame(
    session_id: str = Query(...),
    file: UploadFile = File(...),
):
    """送入一幀 JPEG／PNG → 回傳框／軌跡／衝突／cause（不回標註大圖）。"""
    from web import vision_live as vl

    sess = vl.get_session(session_id)
    if not sess:
        raise HTTPException(404, "session 不存在，請先 /live/start")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空影像")
    img = vl.decode_image_bytes(raw)
    if img is None:
        raise HTTPException(400, "無法解碼影像")
    # 縮小加速
    try:
        import cv2

        h, w = img.shape[:2]
        if w > 960:
            scale = 960 / w
            img = cv2.resize(img, (960, int(h * scale)))
    except Exception:
        pass
    try:
        # 推論放到背景執行緒，分析時其他頁面才不會一起卡住
        return await run_in_threadpool(vl.process_bgr, sess, img)
    except Exception as e:
        raise HTTPException(503, f"YOLO 即時分析失敗：{e}") from e


@app.post("/api/vision/live/rtsp/start")
def vision_live_rtsp_start(body: LiveRtspIn):
    """開始 RTSP／本機片模擬抽幀（安全限制：本機／區網或 /media/*.mp4）。"""
    from web import vision_live as vl

    sess = vl.get_session(body.session_id)
    if not sess:
        raise HTTPException(404, "session 不存在，請先 /live/start")
    try:
        vl.start_rtsp(sess, body.url, ROOT)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {
        "ok": True,
        "session_id": sess.session_id,
        "url": body.url,
        "poll": f"/api/vision/live/status?session_id={sess.session_id}",
        "note": "請輪詢 status.last_result；閒置會自動停止",
    }


@app.post("/api/vision/live/rtsp/stop")
def vision_live_rtsp_stop(session_id: str = Query(...)):
    from web import vision_live as vl

    sess = vl.get_session(session_id)
    if not sess:
        raise HTTPException(404, "session 不存在")
    sess.rtsp_stop.set()
    sess.rtsp_active = False
    sess.watch_mode = False
    return {"ok": True}


class LiveYoutubeIn(BaseModel):
    session_id: str
    video_id: str = Field(..., description="YouTube video id 或完整連結")
    place: str = ""
    watch_mode: bool = Field(
        False, description="長時監看：無預警高風險／衝突突升時自動寫入模擬通報＋原因"
    )
    live_id: str = Field("", description="對應 /api/vision/public-lives 的 id（選填）")


@app.get("/api/vision/public-lives")
def vision_public_lives():
    """公開路口監視直播入口清單（YouTube 等）。"""
    from web.public_lives import list_public_lives

    return {
        "ok": True,
        "lives": list_public_lives(),
        "disclaimer": "公開再播／拼貼直播｜非官方 RTSP｜分析為代理規則示意｜非真 110",
    }


@app.post("/api/vision/live/youtube/start")
def vision_live_youtube_start(body: LiveYoutubeIn):
    """公開 YouTube 直播／影片 → 伺服器抽幀 YOLO；可開長時監看自動通報。"""
    from web import vision_live as vl
    from web.public_lives import get_public_live

    sess = vl.get_session(body.session_id)
    if not sess:
        raise HTTPException(404, "session 不存在，請先 /live/start")

    vid = (body.video_id or "").strip()
    place = (body.place or "").strip()
    yt_url = ""
    if body.live_id:
        item = get_public_live(body.live_id)
        if item:
            vid = item.get("video_id") or vid
            place = place or item.get("title") or item.get("city") or ""
            yt_url = item.get("url") or ""
    # 允許貼完整連結
    parsed = _parse_youtube_id(vid)
    if parsed:
        vid = parsed
        if "youtube.com" in body.video_id or "youtu.be" in body.video_id:
            yt_url = body.video_id.strip()
    if not vid:
        raise HTTPException(400, "請提供有效的 YouTube video_id 或連結")
    try:
        hint = vl.start_youtube_live(
            sess,
            vid,
            place=place or "公開路口直播",
            watch_mode=bool(body.watch_mode),
            youtube_url=yt_url or f"https://www.youtube.com/watch?v={vid}",
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"無法開啟 YouTube 串流：{e}") from e
    return {
        "ok": True,
        "session_id": sess.session_id,
        "video_id": vid,
        "watch_mode": sess.watch_mode,
        "place": sess.place,
        "stream_hint": hint,
        "poll": f"/api/vision/live/status?session_id={sess.session_id}",
        "note": "長時監看請持續輪詢 status；突升高風險會寫 alerts/log.json（非真 110）",
    }


@app.get("/api/vision/raw-demo")
def vision_raw_demo(level: str = Query("中")):
    """YouTube 示範對應的未標註原片（若存在）。"""
    demo = _demo_by_level(level)
    key = demo.get("key") or "sev_mid"
    name_map = {"sev_high": "sev_high.mp4", "sev_mid": "sev_mid.mp4", "sev_low": "sev_low.mp4"}
    raw_name = name_map.get(key, "sev_mid.mp4")
    path = ROOT / "raw" / "vision_demo" / "_yt_raw" / raw_name
    if path.exists():
        return {
            "ok": True,
            "level": level,
            "key": key,
            "video": f"/media/_yt_raw/{raw_name}",
            "annotated": False,
        }
    fb = ROOT / "raw" / "vision_demo" / "clip_accident.mp4"
    if fb.exists() and level == "高":
        return {
            "ok": True,
            "level": level,
            "key": key,
            "video": "/media/clip_accident.mp4",
            "annotated": False,
            "note": "無對應 YT 原片快取，改用事故中裁切原片",
        }
    return {"ok": False, "level": level, "key": key, "video": None, "note": "無未標註原片"}


@app.post("/api/vision/analyze")
async def vision_analyze(file: UploadFile = File(...)):
    """上傳圖／短影片 → YOLO 人／車／機＋風險代理分數。"""
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "空檔案")
    suffix = Path(file.filename or "upload.jpg").suffix.lower() or ".jpg"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(raw)
        path = Path(tmp.name)
    try:
        return await run_in_threadpool(
            lambda: _yolo_analyze_frames(
                _sample_frames_from_path(path, max_frames=10), source="upload", place="上傳分析"
            )
        )
    finally:
        path.unlink(missing_ok=True)


class VisionUrlIn(BaseModel):
    url: str = Field(..., description="YouTube 連結或圖片網址")
    max_sec: int = Field(35, ge=8, le=90, description="YouTube 最多抓取秒數")
    place: str = ""


@app.post("/api/vision/analyze-url")
def vision_analyze_url(body: VisionUrlIn):
    """YouTube 連結或圖片 URL → 下載短片段／圖檔後 YOLO 分析。"""
    url = (body.url or "").strip()
    if not url:
        raise HTTPException(400, "請提供網址")
    place = (body.place or "").strip() or "連結分析（示意）"
    yt_id = _parse_youtube_id(url)
    tmp_dir = Path(tempfile.mkdtemp(prefix="vision_url_"))
    try:
        if yt_id:
            dest = tmp_dir / f"yt_{yt_id}.mp4"
            max_sec = int(body.max_sec or 35)
            _download_youtube_clip(yt_id, dest, max_sec=max_sec)
            frames = _sample_frames_from_path(dest, max_frames=10, max_sec=float(max_sec))
            return _yolo_analyze_frames(
                frames,
                source="youtube_url",
                place=place,
                youtube_url=f"https://www.youtube.com/watch?v={yt_id}",
            )
        # 圖片直連（需副檔名或明確 image content-type）
        if re.search(r"\.(jpg|jpeg|png|webp|bmp)(\?|$)", url, re.I):
            dest = tmp_dir / "remote_image.jpg"
            _download_image_url(url, dest)
            frames = _sample_frames_from_path(dest, max_frames=1)
            return _yolo_analyze_frames(frames, source="image_url", place=place, youtube_url=url)
        raise HTTPException(400, "僅支援 YouTube 連結，或附副檔名的圖片網址（.jpg/.png…）")
    finally:
        try:
            for p in tmp_dir.glob("*"):
                p.unlink(missing_ok=True)
            tmp_dir.rmdir()
        except Exception:
            pass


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
