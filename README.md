# 台灣交通路口風險與改善排序系統

預設範圍：台南市永康區｜特徵年：110–113（①不含答案年）｜①主作品 跨區基準＋EB｜回測見②

用 110–114 傷亡事故＋OSM 路段，排出高風險路段與 CMF 改善工法。

**網頁介面：FastAPI ＋ 原生靜態前端（HTML／CSS／JS／Leaflet）**，三版面：①事故與建設分析（主）、②回測證明（延伸）、③影像風險與模擬通報（延伸）。（舊版 Streamlit 在 `app/streamlit_app.py`，**已停用**：公式說明停在舊模型，請勿用於展示。）

## 快速開始

```bash
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python run_all.py --skip-existing
uvicorn web.server:app --host 0.0.0.0 --port 8000
```

瀏覽 http://localhost:8000

### 三版面

| 版面 | 內容 | 定位 |
| --- | --- | --- |
| ① `/` | 112／113 地圖、模型風險、原因／改善、CMF 預算（**不含 114**） | **主作品** |
| ② `/traffic` | **114 只做對比**：預測（110–113）vs 114 真實、Capture、Top15 | 時間驗證 |
| ③ `/vision` | YouTube 三級 demo、本地模擬片、通報紀錄 | 延伸應用 |

**防洩漏**：預測特徵／排序只用 110–113；114 不當預測變數，僅②對比。

## 一市版套＋專案匯入＋AI 助手

- 左欄可選**全台縣市**（同時最多一市）。內建就緒：臺南市（永康示範包）；其他市可「開始計算」或匯入事故後產出專案 pack。
- **專案資料夾**（`user_projects/`）：匯入事故／施工 CSV（需 `lat,lon`）、啟用／刪除列、整包刪除；**不改原永康檔**。就緒 pack 可切換，地圖與資料一併換。
- **縣市計算**：勾選訓練年 112／113／114、預測年 115 →「開始計算」顯示進度％；結果寫入專案（`pipeline/city_run.py`）。無該縣資料時需先匯入事故。
- **AI 助手**（三版面）：解釋／改善、Capture、建設、換頁、圖層、開匯入；只操作既有控制、不改版面。
- API：`/api/cities*`、`/api/projects*`、`/api/jobs/city-run`、`/api/agent/chat`、`/api/overlay`
- 可選 LLM：`OPENAI_API_KEY`（可加 `OPENAI_BASE_URL`／`OPENAI_MODEL`）。

## 管線

| 步驟 | 腳本 | 產出 |
| --- | --- | --- |
| α1 | `notebooks/01_dedup_tainan.py` | `clean/cases_tainan.parquet`、`docs/quality_report.md` |
| α2 | `notebooks/02_osm_snap.py` | `features/segments.parquet`、`clean/cases_snapped.parquet` |
| α3 | `notebooks/03_features.py` | `features/segment_features.parquet` |
| α4 | `notebooks/04_models_capture.py` | `risk/risk_table.parquet`、`capture.json`、`missed_case.json` |
| β1 | `notebooks/05_cmf_budget.py` | `segment_cards.json`、`budget_lists.json` |
| γ | `06`–`09` | YOLO、sklearn、實測表、geojson／學校旗標 |

## 主證據（重跑後以 JSON 為準）

- 去重：臺南原始列 → 去重案（見 `clean/dedup_meta.json`）
- 路口單元 25m＋路段 30m；未吸附件數見 `features/snap_meta.json`／`docs/snap_report.md`
- Capture@10/20/30%＋隨機基準＋路長覆蓋（`risk/capture.json`）
- 漏網 3–5 與誤報：`risk/missed_case.json`、`risk/false_positives.json`
- 主模型 跨區基準＋EB；YOLO 為加值
- 模型挑選與 114 年驗證：`scripts/model_select.py`、`scripts/verify_new_model.py`，說明見 `docs/公開資料增補測試.md`
- 縣市專案：`pipeline/city_run.py` 對行政區用同一套新模型（`pipeline/city_v2.py`）；匯入自有事故或整個縣市計算時仍用舊版公式。重算既有專案：`python pipeline/batch_taiwan_districts.py --refresh`

## 誠信三句

1. 無全市車流量，風險是「每處每年期望件數」，不是每輛車的風險  
2. CMF 未經臺南施工前後校正  
3. 件數＜5 不解讀原因；號誌秒數僅示範路口實測

## 文件

- `docs/作品說明書草稿.md`、`docs/來源表.md`、`docs/影片腳本_2分30秒.md`
- `docs/學習筆記_網路上工具與方法.md`（HSM／CMF／運研所／OSMnx → 程式對照）
- 成片／切結：`submit/`
