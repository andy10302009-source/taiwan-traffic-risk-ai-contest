"""內嵌 AI 助手：解釋路段、建議改善、查資料、產出 ui_actions（跨三版面有限操作）。"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from web.cities import get_active_city, list_cities, list_districts
from web.data_loader import (
    load_bundle,
    train_label_of,
    missed_public,
    place_label,
    row_to_public,
)

# 短路名；用逐字元掃描避免「看看中華路」整段吞掉
_ROAD_RE = re.compile(r"([\u4e00-\u9fff0-9]{1,4}(?:路|街|大道|巷|橋))")
_ROAD_BAD = re.compile(r"[和與及、看找查到的請幫我]")
_FORMULA_TOPICS = {
    "eb": ("EB", "eb"),
    "empirical bayes": ("EB", "eb"),
    "貝氏": ("EB", "eb"),
    "hsm": ("EB", "eb"),
    "年化": ("EB", "eb"),
    "psi": ("PSI", "psi"),
    "超額": ("PSI", "psi"),
    "cmf": ("CMF", "cmf"),
    "工法係數": ("CMF", "cmf"),
    "delta": ("CMF", "cmf"),
    "Δ": ("CMF", "cmf"),
    "capture": ("Capture", "capture"),
    "涵蓋": ("Capture", "capture"),
    "相對風險": ("r", "r"),
    "單位路長": ("r", "r"),
    "r_hsm": ("r", "r"),
    "nb": ("NB", "nb"),
    "poisson": ("NB", "nb"),
    "負二項": ("NB", "nb"),
    "φ": ("NB", "nb"),
    "離散": ("NB", "nb"),
    "spf": ("NB", "nb"),
}


def _segment_public(segment_id: str | None) -> dict | None:
    if not segment_id:
        return None
    df = load_bundle()["df"]
    hit = df[df["segment_id"] == segment_id]
    if hit.empty:
        return None
    return row_to_public(hit.iloc[0])


def _label_year_count(segment_id: str | None) -> str:
    """114 對比件數：公開卡刻意不帶 y_114，這裡另外從資料包取，避免一律顯示 0。"""
    df = load_bundle()["df"]
    if "y_114" not in df.columns:
        return "—"
    hit = df.loc[df["segment_id"] == segment_id, "y_114"].dropna()
    return str(int(hit.iloc[0])) if len(hit) else "—"


def explain_segment(segment_id: str | None) -> dict:
    pub = _segment_public(segment_id)
    if not pub:
        return {
            "reply": "請先在上方「地點選取」選一個路段／路口，或告訴我路名。",
            "facts": [],
            "ui_actions": [],
        }
    insuf = int(pub.get("sample_insufficient") or 0) == 1
    kind = "交叉路口" if pub.get("unit_type") == "intersection" else "路段"
    reason = pub.get("reasons_text") or "—"
    if insuf:
        reply = f"「{pub['name']}」是{kind}；訓練期樣本偏少，不解讀工法，建議先現場勘查。"
    else:
        reply = f"「{pub['name']}」是{kind}；主因偏「{reason}」。數字見下方；可按「建議改善」。"
    facts = [
        {"label": "地點", "value": pub["name"]},
        {"label": f"訓練年 {pub.get('train_label')}", "value": pub.get("train_counts")},
        {"label": "114（對比）", "value": _label_year_count(segment_id)},
        {"label": "EB", "value": f"{float(pub.get('eb') or 0):.2f}"},
        {"label": "r", "value": f"{float(pub.get('r') or 0):.3f}"},
        {"label": "相對全市", "value": f"{pub.get('pct_above_city', '—')}%"},
        {"label": "原因", "value": reason},
        {"label": "公式提示", "value": "可問「公式解釋」"},
    ]
    return {
        "reply": reply,
        "facts": facts,
        "ui_actions": [{"type": "focus_segment", "segment_id": pub["segment_id"]}],
        "segment": pub,
    }


def _resolve_segment_id_from_message(message: str, selected_segment_id: str | None = None) -> str | None:
    """優先用問題裡的路名定位；沒有才用目前選取點。"""
    roads = _extract_road_names(message or "")
    # 「中華路」這類可能被切成多段；也接受整句含路名
    if not roads:
        for tip in ("中華路", "南台街", "西勢路", "中正路", "中山路"):
            if tip in (message or ""):
                roads.append(tip)
    best = None
    best_r = -1.0
    for road in roads:
        for h in _search_places(road, limit=5):
            name = str(h.get("name") or "")
            # 路名要真的出現在地點名裡，避免「中華」誤打到無關點
            if road not in name and road.replace("台", "臺") not in name:
                continue
            rr = float(h.get("r") or 0)
            if rr > best_r:
                best_r = rr
                best = str(h.get("segment_id") or "")
    if best:
        return best
    return selected_segment_id or None


def why_treatment_helps(segment_id: str | None, message: str = "") -> dict:
    """說明為何建議待轉／左轉等建設（依該點原因占比＋工法，不空談）。"""
    pub = _segment_public(segment_id)
    if not pub:
        return {
            "reply": "請先選地點，或在問題裡寫出路名（例如中華路 × 南台街），我才能依資料說明。",
            "facts": [],
            "ui_actions": [],
        }
    improve = pub.get("improve") or {}
    short = improve.get("short") or pub.get("treatment_short") or "對應工法"
    plan = improve.get("plan") or pub.get("action_plan") or "—"
    reasons = pub.get("reasons_text") or "—"
    insuf = int(pub.get("sample_insufficient") or 0) == 1
    msg = message or ""
    asked_wait = any(k in msg for k in ("待轉", "代轉", "左轉", "左轉動線", "機車待轉"))

    if "機車" in reasons or asked_wait:
        reply = (
            f"「{pub['name']}」機車相關占比偏高，待轉／左轉動線可減少直行與左轉交織；"
            f"對準工法「{short}」。細節與數字見下方。"
        )
    else:
        reply = f"「{pub['name']}」對準工法「{short}」，依事故型態而非憑空指定。數字見下方。"
    if insuf:
        reply += " 樣本偏少，施工前需現場勘查。"
    return {
        "reply": reply,
        "facts": [
            {"label": "地點", "value": pub["name"]},
            {"label": "原因", "value": reasons},
            {"label": "工法", "value": short},
            {"label": "計畫", "value": (plan or "—")[:80]},
            {"label": "EB", "value": f"{float(pub.get('eb') or 0):.2f}"},
            {"label": "CMF少件", "value": f"{float(pub.get('delta') or 0):.1f}"},
        ],
        "ui_actions": [{"type": "focus_segment", "segment_id": pub["segment_id"], "name": pub["name"]}],
        "segment": pub,
    }


def suggest_treatment(segment_id: str | None) -> dict:
    pub = _segment_public(segment_id)
    if not pub:
        return {
            "reply": "請先選取地點，我才能依該路段資料建議改善。",
            "facts": [],
            "ui_actions": [],
        }
    improve = pub.get("improve") or {}
    insuf = int(pub.get("sample_insufficient") or 0) == 1
    actions: list[dict] = [{"type": "focus_segment", "segment_id": pub["segment_id"]}]
    if insuf or not pub.get("recommend"):
        reply = (
            f"「{pub['name']}」"
            + ("樣本不足，" if insuf else "型態不符既有工法，")
            + "暫不建議施工；先現場勘查。"
        )
        return {
            "reply": reply,
            "facts": [
                {"label": "地點", "value": pub["name"]},
                {"label": "建議", "value": "暫不施工／先勘查"},
                {"label": "說明", "value": (improve.get("plan") or pub.get("action_plan") or "—")[:80]},
            ],
            "ui_actions": actions,
            "segment": pub,
        }
    short = improve.get("short") or pub.get("treatment_short") or "改善工法"
    plan = improve.get("plan") or pub.get("action_plan") or "—"
    delta = pub.get("delta")
    reply = f"建議「{short}」於「{pub['name']}」。數字見下方；可說「加入建設」或到②看前後車流。"
    actions.append({"type": "add_construction", "segment_id": pub["segment_id"], "name": pub["name"]})
    return {
        "reply": reply,
        "facts": [
            {"label": "地點", "value": pub["name"]},
            {"label": "工法", "value": short},
            {"label": "計畫", "value": (plan or "—")[:80]},
            {"label": "CMF少件", "value": f"{float(delta or 0):.1f}"},
            {"label": "成本", "value": str(pub.get("cost_level") or "—")},
        ],
        "ui_actions": actions,
        "segment": pub,
    }


def _search_places(q: str, limit: int = 8) -> list[dict]:
    df = load_bundle()["df"]
    qq = (q or "").strip().lower()
    rows = []
    for _, r in df.iterrows():
        name = place_label(r)
        sid = str(r.get("segment_id") or "")
        if not qq or qq in name.lower() or qq in sid.lower():
            rows.append({"segment_id": sid, "name": name, "r": float(r.get("r") or 0)})
    rows.sort(key=lambda x: -x["r"])
    return rows[:limit]


def _train_label() -> str:
    """目前資料的訓練年（新模型 110–113；舊算法專案 112–113）。"""
    return train_label_of(load_bundle()["df"])


def _capture_facts() -> tuple[str, list[dict]]:
    cap = load_bundle()["capture"]

    def pct_num(k, default=None):
        v = cap.get(k, default)
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def pct(k, default=None):
        v = pct_num(k, default)
        return "—" if v is None else f"{v * 100:.1f}%"

    model = pct_num("Capture_model_10pct")
    hot = pct_num("Capture_hotspot113_10pct")
    gap = None
    if model is not None and hot is not None:
        gap = (model - hot) * 100
    gap_txt = (
        f"模型比純113熱點多 {gap:+.1f} 個百分點"
        if gap is not None
        else "對照熱點／隨機基準見下方"
    )
    reply = (
        "Capture＝依風險排前 k% 的單元，能涵蓋答案年多少真實事故（不是分類準確率）。\n"
        f"目前 @10%：模型 {pct('Capture_model_10pct')}｜熱點 {pct('Capture_hotspot113_10pct')}｜"
        f"隨機 {pct('Capture_random_10pct_mean')}。{gap_txt}。"
        "完整曲線與對照圖在版面②。"
    )
    facts = [
        {"label": "Capture@10% 模型", "value": pct("Capture_model_10pct")},
        {"label": "Capture@10% 熱點", "value": pct("Capture_hotspot113_10pct")},
        {"label": "隨機@10%", "value": pct("Capture_random_10pct_mean")},
        {
            "label": "模型−熱點",
            "value": f"{gap:+.1f} ppt" if gap is not None else "—",
        },
        {"label": "說明", "value": (cap.get("disclaimer") or "訓練年預測；答案年只對比")[:60]},
    ]
    return reply, facts


def _faq(reply: str, facts: list[dict] | None = None, actions: list[dict] | None = None) -> dict:
    return {
        "reply": _to_traditional(reply),
        "facts": facts or [{"label": "類型", "value": "常見問題"}],
        "ui_actions": actions or [],
    }


def _knowledge_faq(message: str) -> dict | None:
    """常問知識庫（優先於罐頭自我介紹／LLM）。"""
    msg = (message or "").strip()
    if not msg:
        return None
    low = msg.lower()

    # —— 目錄 ——
    if any(k in msg for k in ("常見問題", "常問", "FAQ", "faq", "你可以問什麼", "會答什麼", "問題列表")):
        return _faq(
            "【常見問題目錄】直接複製問我即可：\n"
            "1) 訓練年預測資料和114的實際資料代表什麼\n"
            "2) 為什麼不能用114訓練／什麼是洩漏\n"
            "3) 公式解釋｜什麼是NB／EB／PSI／r／CMF／Capture\n"
            "4) 三個版面差在哪／本系統在做什麼／本頁在做什麼\n"
            "5) 預算怎麼排序／建設優先怎麼決定\n"
            "6) 什麼是漏網\n"
            "7) 匯入資料怎麼做／計算要多久\n"
            "8) 決策原型限制（AADT、CMF、樣本）\n"
            "9) 假車流／YOLO算不算主模型\n"
            "10) 為什麼待轉／左轉可能有效\n"
            "也可選地點後問「解釋此地」「建議改善」，或按「完整導覽」。",
            [{"label": "目錄", "value": "10 類常問＋公式"}],
        )

    # —— 系統定位 ——
    if any(
        k in msg
        for k in (
            "本系統在做什麼",
            "這個系統",
            "作品在做",
            "專題在做",
            "系統簡介",
            "系統目的",
            "為什麼做這個",
        )
    ):
        return _faq(
            "【系統在做什麼】\n"
            "「台灣交通路口風險與改善排序系統」：用警政 110–114 傷亡開放資料＋OSM 路網，"
            f"只以 {_train_label()} 訓練 NB／Poisson＋EB，排出高風險路口／路段與改善建議；"
            "114 只在②回測驗證 Capture。目標是「先數據排序、再重點勘查」，"
            "不是取代現場，也不保證施工後一定少幾件。\n"
            "三版面：①主作品（風險地圖／原因／預算清單）②車流示意＋回測③影像延伸（YOLO）。",
            [{"label": "主模型", "value": "NB＋EB"}, {"label": "回測", "value": "114 僅②"}],
        )

    # —— 三版面 ——
    if any(k in msg for k in ("三個版面", "三版面", "①②③", "頁面差", "版面差", "各頁差別")):
        return _faq(
            "【三版面差別】\n"
            f"• ①事故與建設（主）：{_train_label()} 真實／模型風險地圖、原因、改善、預算清單。不含114訓練。\n"
            "• ②車流與回測：預算建設前後假車流；左預測、右114真實；算 Capture。\n"
            "• ③影像通報：YOLO 延伸 demo，不取代①主模型。\n"
            "切換可說「切到①／②／③」或按側欄連結。",
            [{"label": "主作品", "value": "①"}, {"label": "回測", "value": "②"}],
        )

    # —— 洩漏（須在年分總覽之前，避免「為什麼不用114」被年分題吃掉）——
    if any(
        k in msg
        for k in (
            "洩漏",
            "泄漏",
            "不能用114",
            "為什麼不用114",
            "為何不用114",
            "為什麼不能用114",
            "標籤洩漏",
            "label leak",
            "用答案",
        )
    ):
        return _faq(
            "【為什麼114不能進訓練】\n"
            "若把114真實事故拿來當特徵或排序依據，等於考試先看答案，Capture 會虛高（洩漏）。\n"
            f"本系統規定：特徵／排序／①地圖主流程只用{_train_label()}；114只在②當對照答案。\n"
            "側欄若誤勾114進訓練，後端仍會自 y_train 剔除114並標示誠實旗標。",
            [{"label": "防洩漏", "value": "114 不進①訓練"}, {"label": "回測", "value": "僅版面②"}],
        )

    # —— 年分／預測／實際（最常問）——
    yearish = any(
        k in msg
        for k in (
            "112",
            "113",
            "114",
            "115",
            "預測",
            "實際",
            "真實",
            "訓練",
            "回測",
            "答案年",
            "特徵年",
            "holdout",
            "代表什麼",
            "是什麼意思",
            "有什麼差別",
            "差在哪",
            "怎麼分",
            "預測資料",
            "實際資料",
        )
    )
    if yearish and any(
        k in msg for k in ("112", "113", "114", "115", "預測", "實際", "真實", "訓練", "回測", "資料", "年")
    ):
        return _faq(
            f"【{_train_label()} 與 114 資料分別代表什麼】\n"
            f"• {_train_label()}＝訓練／特徵年（真實事故件數）\n"
            "  用來建模型、算 μ／EB／風險 r、排改善優先順序。"
            f"①地圖「112／113 年件數」＝真實件數；「模型預期風險」＝用 {_train_label()} 訓出的預測，不是 114。\n"
            "• 114＝回測答案年（真實事故，對照用）\n"
            "  不參與①訓練與排序，防洩漏。②左＝模型預測、右＝114 真實，看 Capture。\n"
            "• 115＝預設向前預測年（可改）。\n"
            f"一句話：{_train_label()} 負責學與預測排序；114 負責事後對答案。",
            [
                {"label": "訓練年", "value": f"{_train_label()}（真實）"},
                {"label": "模型預測", "value": f"由 {_train_label()} 算出"},
                {"label": "114", "value": "回測答案（真實）"},
                {"label": "115", "value": "向前預測年"},
            ],
            [{"type": "navigate", "page": "/traffic"}, {"type": "spotlight", "selector": "#flowMaps,.flow-maps", "ms": 3500}],
        )

    # —— Capture ——
    if "capture" in low or any(k in msg for k in ("涵蓋率", "什麼是Capture", "Capture是什麼", "抓熱點")):
        reply, facts = _capture_facts()
        return _faq(
            "【Capture】\n" + reply + "\n可到版面②看曲線與對照圖。",
            facts,
            [{"type": "navigate", "page": "/traffic"}],
        )

    # —— 公式短答（詳細仍走 open_algo）——
    if any(k in msg for k in ("什麼是NB", "NB是什麼", "什麼是Poisson", "負二項", "什麼是SPF")):
        return _explain_formula("NB公式")
    if any(k in msg for k in ("什麼是EB", "EB是什麼", "Empirical Bayes", "貝氏", "什麼是HSM", "年化EB")):
        return _explain_formula("EB公式")
    if any(k in msg for k in ("什麼是PSI", "PSI是什麼", "超額期望")):
        return _explain_formula("PSI公式")
    if any(k in msg for k in ("什麼是CMF", "CMF是什麼", "工法係數", "什麼是Δ", "少件Δ")):
        return _explain_formula("CMF公式")
    if any(k in msg for k in ("什麼是風險", "r是什麼", "相對風險", "單位路長", "什麼是r_hsm")):
        return _explain_formula("相對風險")
    if any(k in msg for k in ("什麼是μ", "mu是什麼", "y_train", "訓練件數", "什麼是φ")):
        return _faq(
            "【μ／y_train／φ】\n"
            "• μ＝NB／Poisson 估的「這類路口平常大概幾件」。\n"
            f"• y_train＝{_train_label()} 真實件數合計。\n"
            "• φ＝離散參數；EB 權重 w＝1/(1+訓練期合計 μ/φ)。\n"
            "資料多、μ不穩 → 更信 y_train。排序看 r，不是單一 μ：新模型用「每處每年期望件數」（年化 EB，不除以路長）；匯入自有事故或整個縣市的專案用 EB／路長 L。",
            [
                {"label": "μ", "value": "模型平常水準"},
                {"label": "y_train", "value": f"{_train_label()}真實合計"},
                {"label": "φ", "value": "離散／EB權重"},
            ],
            [{"type": "open_algo", "mark": "eb"}, {"type": "spotlight", "selector": '[data-agent="eb"]', "ms": 4200}],
        )

    # —— 預算／排序 ——
    if any(
        k in msg
        for k in (
            "預算怎麼",
            "怎麼排序",
            "建設優先",
            "優先順序",
            "效益成本",
            "為什麼選這些",
            "推薦清單",
            "改善清單怎麼",
        )
    ):
        return _faq(
            "【預算／建設怎麼排序】三步：\n"
            "1) 風險：r＝EB／L，找出相對高風險單元。\n"
            "2) 型態門檻＋CMF：機車／行人等占比夠才給對應工法；條件不符不硬推。"
            "用 μ_after＝EB·(1−p+p·CMF) 估預期少件 Δ。\n"
            "3) 預算內依效益／成本比貪婪選案；預算不足的進「暫緩」並說明原因。\n"
            "CMF與單價為示意、未經本地前後校正→只協助排序，非施工保證。",
            [{"label": "主軸", "value": "r → CMF → 效益/成本"}, {"label": "誠實", "value": "CMF非保證"}],
        )

    # —— 漏網 ——
    if any(k in msg for k in ("什麼是漏網", "漏網是什麼", "漏網意思", "誤報", "假陽性")):
        return _faq(
            "【漏網】\n"
            "指「113熱點前段沒抓到、但模型有抓、且114真的變多／仍高」這類對照案例，"
            "用來說明「只看去年熱點」可能漏掉的地方。\n"
            f"目前主案例是「{missed_public()['place']}」；可按「漏網」或側欄「定位漏網」看地圖。"
            "另有熱點有、模型也高但後續未必最急的情況，需搭配現場判斷。",
            [{"label": "漏網", "value": "熱點未進前段但模型有"}],
        )

    # —— 限制 ——
    if any(
        k in msg
        for k in (
            "限制",
            "缺點",
            "不可信",
            "準不準",
            "保證",
            "AADT",
            "車流量",
            "沒有流量",
            "樣本不足",
            "高快速",
        )
    ):
        return _faq(
            "【重要限制（請一定知道）】\n"
            "• 無全市 AADT／完整車流量 → 無法算「每輛車的風險」，只能比較地點的事故多寡。\n"
            "• CMF 來自國外文獻示意，未經臺南施工前後校正 → 只排序參考，不保證少件。\n"
            "• 訓練期件數＜5 → 不解讀工法，建議先勘查。\n"
            "• 高快速／聯外需獨立 SPF，混市區模型會偏弱。\n"
            "• ②假車流、③YOLO＝延伸demo，不是①主預測。\n"
            "本系統是決策原型：縮小勘查清單，不是自動施工證明。已打開側欄「決策原型限制」。",
            [{"label": "分母", "value": "無車流量"}, {"label": "CMF", "value": "未本地校正"}],
            [
                {"type": "navigate", "page": "/"},
                {"type": "open_honesty"},
                {"type": "spotlight", "selector": "#honestyCard", "ms": 4500},
            ],
        )

    # —— 資料處理 ——
    if any(k in msg for k in ("怎麼去重", "吸附", "OSM", "路口怎麼對", "25m", "30m", "座標")):
        return _faq(
            "【資料怎麼進模型】\n"
            "1) 去重：同一天同時段同類別、經緯度到小數五位相同→併一筆，避免灌水。\n"
            "2) 吸附：事故先貼最近路口（25m），其餘貼路段（30m），才能按單元計件。\n"
            "3) 示範永康定位成功率約87%；他市依匯入／raw品質而變。\n"
            f"接著才用{_train_label()}計 y_train、估μ、算EB。",
            [{"label": "路口", "value": "25m"}, {"label": "路段", "value": "30m"}],
        )

    # —— 匯入／計算時間 ——
    if any(k in msg for k in ("計算多久", "要算多久", "跑多久", "匯入多久", "多久才好")):
        return _faq(
            "【匯入／計算要多久】\n"
            "• 匯入CSV／Excel：通常幾秒（只寫入專案）。\n"
            "• 「開始計算」：單一行政區約1–3分鐘，較大或全市可到5–9分鐘"
            "（OSM吸附＋特徵＋EB最久）。\n"
            "側欄進度條會顯示步驟；完成後切該專案即可看地圖。",
            [{"label": "匯入", "value": "數秒"}, {"label": "計算", "value": "約1–9分"}],
        )

    if any(k in msg for k in ("怎麼匯入", "如何匯入", "匯入教學", "上傳教學")):
        return _faq(
            "【怎麼匯入】\n"
            "1) 按「匯入資料」或跟我說要哪個「縣市＋行政區」。\n"
            "2) 側欄選／新建專案→選事故或施工→選CSV／Excel（需 lat/lon）→匯入。\n"
            "3) 可用「篩選／刪除列」清錯列；再按「開始計算」（匯入自有事故時用舊版算法，訓練112–113）。\n"
            "不改原永康內建檔；資料在 user_projects。",
            [{"label": "必要欄", "value": "lat/lon"}],
            [{"type": "navigate", "page": "/"}, {"type": "open_import"}],
        )

    # —— 假車流／YOLO ——
    if any(k in msg for k in ("假車流", "車流是真", "塞車怎麼來", "流動怎麼")):
        return _faq(
            "【②假車流】\n"
            "流量／塞車由風險、路長、速限等合成示意，不是實測偵測器。"
            "建設後用CMF把EB調降，塞車指數略降＝示意對照。\n"
            "時段／天氣可調倍率；請當溝通工具，不當交通量測報告。",
            [{"label": "②車流", "value": "示意非實測"}],
            [{"type": "navigate", "page": "/traffic"}],
        )

    if any(k in low for k in ("yolo",)) or any(
        k in msg for k in ("影像頁", "版面三在做", "③在做", "影像算不算", "YOLO是")
    ):
        return _faq(
            "【③影像／YOLO】\n"
            "YOLOv8n 延伸demo：可上傳圖／短片、貼 YouTube 連結或圖片網址分析，產出標註幀＋風險等級＋模擬通報稿。\n"
            "它不是①的主預測模型；主排序仍是 NB＋EB。\n"
            "可說「切到③」查看。",
            [{"label": "主模型", "value": "NB＋EB"}, {"label": "YOLO", "value": "延伸"}],
            [{"type": "navigate", "page": "/vision"}],
        )

    # —— 待轉通識（無路名時）——
    if any(k in msg for k in ("待轉", "代轉", "左轉動線", "機車待轉")) and not _extract_road_names(msg):
        return _faq(
            "【為何常建議機車待轉／左轉動線】\n"
            "當路口訓練期「機車相關」事故占比偏高，常見衝突是直行車與左轉／待轉機車動線交織。"
            "劃設待轉區並釐清左轉保護／專用時相，是對準此型態的工程對策（運研所／CMF概念）。\n"
            "是否適合要看該點占比與樣本；可先選地點或寫出路名再問「為什麼待轉有效」。"
            "記住：CMF估算非保證減量。",
            [{"label": "對準型態", "value": "機車相關偏高"}],
        )

    # —— 熱點 vs 模型 ——
    if any(k in msg for k in ("只看熱點", "跟熱點差", "為什麼不用熱點", "歷史熱點")):
        return _faq(
            "【為何不只畫去年熱點】\n"
            "只跟113件數熱點，容易漏「熱點不顯眼但模型預期升高、114真的變多」的點（漏網）。\n"
            "本系統用EB把模型μ與真實y_train加權，再用r排序，並以114 Capture對照熱點／隨機基準。"
            "熱點仍可當對照，但不是唯一依據。",
            [{"label": "對照", "value": "模型 vs 熱點 vs 隨機"}],
        )

    # —— 對照模型 ——
    if any(k in msg for k in ("LightGBM", "對照算法", "為什麼不用樹模", "R²", "準確率")):
        return _faq(
            "【對照算法／指標】\n"
            "主排序＝跨區環境基準＋EB。對照組是 113 熱點、四年歷史件數、純環境基準與隨機，比 Capture＠10／20／30%。\n"
            "計數資料不以 R² 當主指標；也不講「分類準確率」。重點是有沒有抓到答案年事故（Capture）。",
            [{"label": "主排序", "value": "NB＋EB"}, {"label": "主指標", "value": "Capture"}],
        )

    # —— 助手能力 ——
    if any(k in msg for k in ("你會什麼", "你能做什麼", "助手功能", "怎麼用助手")):
        return _faq(
            "【我能做什麼】\n"
            "• 答常問：年分、公式、Capture、預算、限制、匯入…\n"
            "• 選地點後：解釋此地、建議改善、為何待轉有效\n"
            "• 操作：切①②③、開匯入、導覽、切圖層、加入建設、對焦地圖\n"
            "說「常見問題」可看目錄。我只操作既有控制，不改版面結構。",
            [{"label": "入口", "value": "常見問題"}],
        )

    if any(k in msg for k in ("什麼是風險", "r是什麼", "相對風險", "EB是什麼", "PSI是什麼")):
        return _explain_formula(msg)

    return None


def _page_help(page: str) -> dict:
    if page.startswith("/traffic"):
        reply = (
            "【本頁②在做什麼】呈現／回測頁，證明①排序有用。\n"
            "• Capture：訓練年預測 vs 答案年涵蓋率（非分類準確率）\n"
            "• 預算建設清單 → 假車流施工前／後對照（示意，非路況感測）\n"
            "• 左預測／右答案年地圖，方便講對上與漏網\n"
            "可問「解釋Capture」「解釋此地」「施工前／後車流」，或按「導覽」。"
        )
        return {
            "reply": reply,
            "facts": [
                {"label": "版面", "value": "② 呈現／回測"},
                {"label": "主證據", "value": "Capture＋對照圖"},
            ],
            "ui_actions": [
                {"type": "spotlight", "selector": "#capMetrics,#flowMaps,#residUnderTable", "ms": 4200}
            ],
        }
    if page.startswith("/vision"):
        reply = (
            "【本頁③在做什麼】影像延伸 Demo，不是主排序。\n"
            "• YouTube／本地／上傳 → YOLO 人車機＋代理風險等級\n"
            "• 「一條規則→通報文案」可口述模擬通報（只寫 log，非真 110）\n"
            "• 右側「對讀①」＝目前分析範圍路段卡；示範片路口可能不同\n"
            "可問「規則到通報」「公式解釋」或「切到①」。"
        )
        return {
            "reply": reply,
            "facts": [
                {"label": "版面", "value": "③ 影像 Demo"},
                {"label": "定位", "value": "延伸／非主模型"},
            ],
            "ui_actions": [
                {"type": "spotlight", "selector": "#ruleStoryPanel,#sharedRisk,#linkedBox", "ms": 4200}
            ],
        }
    reply = (
        "【本頁①在做什麼】主作品：風險地圖＋原因＋有限預算先修哪。\n"
        f"• 只用 {_train_label()} 訓練／排序；114 不進①（防洩漏）\n"
        "• 地圖、預算與回測都用同一個年化 EB；匯入自有事故或整個縣市的專案地圖用舊 EB／r\n"
        "• 側欄有公式、決策原型限制、縣市／專案匯入\n"
        "可問「公式解釋」「解釋Capture」「定位漏網」「決策原型限制」，或按「完整導覽」。"
    )
    return {
        "reply": reply,
        "facts": [
            {"label": "版面", "value": "① 主作品"},
            {"label": "主模型", "value": "NB＋EB"},
        ],
        "ui_actions": [
            {"type": "spotlight", "selector": "#map,#budgetTable,#honestyCard", "ms": 4200}
        ],
    }


def _project_context(active_project_id: str | None) -> dict | None:
    try:
        from web.projects import get_active_project, read_manifest

        if active_project_id:
            try:
                return read_manifest(active_project_id)
            except Exception:
                pass
        return get_active_project() or None
    except Exception:
        return None


def _explain_formula(message: str) -> dict:
    msg = message or ""
    low = msg.lower()
    topic_key = None
    topic_label = "EB"
    mark = "eb"
    if low.strip() == "r":
        topic_key = mark = "r"
        topic_label = "r"
    for k, (lab, mk) in ({} if topic_key else _FORMULA_TOPICS).items():
        if k in low or k in msg:
            topic_key = mk
            topic_label = lab
            mark = mk
            break
    overview = bool(
        re.search(r"公式解釋|解釋公式|算法說明|公式一覽|全部公式", msg)
        or msg.strip() in {"公式", "公式解釋"}
    ) and not topic_key
    if overview or (topic_key is None and "公式" in msg):
        reply = (
            "【公式總覽｜可直接口述】\n"
            "主模型＝NB／Poisson 估 μ，再做 EB 融合真實件數。\n"
            "• μ：由其他行政區的路網與周邊事故學來\n"
            "• 排序 r：新模型用「每處每年期望件數」（年化 EB，不除以路長）；匯入自有事故或整個縣市的專案用 EB／路長 L\n"
            "• PSI＝EB_annual−μ｜Capture@k＝前 k% 涵蓋答案年事故\n"
            "• 預算 Δ≈EB_annual·p·(1−CMF)（只協助排序，非施工保證）\n"
            "已打開側欄①主算法。"
        )
        mark = "eb"
        topic_label = "公式總覽"
        topic_key = "overview"
    else:
        if topic_key is None:
            topic_key = "eb"
            topic_label = "EB"
            mark = "eb"
        texts = {
            "nb": (
                "NB／Poisson 先估「這類路口平常大概幾件」μ（SPF）。\n"
                "計數資料離散用 φ（越大越接近 Poisson）。μ 不是最終排序，"
                "還要和訓練期真實件數做 EB 融合。新模型的 μ 由其他行政區學來。"
            ),
            "eb": (
                "EB（Empirical Bayes）融合模型 μ 與訓練真實 y_train：\n"
                "EB_annual = [w·(μ·Y) + (1−w)·y_train] ÷ Y，w = 1/(1+μ·Y/φ)，Y＝訓練年數。\n"
                "結果是「每處每年期望件數」，用來排序、算預算與回測。\n"
                "μ 不穩、真實件數多 → 更信 y_train。匯入自有事故或整個縣市的專案，地圖仍用舊版未年化的 EB。"
            ),
            "psi": (
                "PSI（Potential for Safety Improvement）＝ EB_annual − μ。\n"
                "比「同類平常」多出的期望件數＝改善潛力；愈高愈值得排進預算。"
                "不是保證施工後一定少幾件。"
            ),
            "r": (
                "風險 r 是地圖與清單的排序依據：新模型用「每處每年期望件數」（年化 EB，不除以路長）；匯入自有事故或整個縣市的專案用 EB／路長 L。\n"
                "無全市 AADT，所以 r 不是「每輛車的風險」，車多的路口自然較高。"
            ),
            "capture": (
                "Capture@k：依風險排前 k% 的單元，涵蓋答案年多少真實事故。\n"
                "愈高愈會抓熱點；不是分類準確率、也不是 accuracy。"
                "詳細數字與曲線請看版面②（或問「解釋Capture」）。"
            ),
            "cmf": (
                "CMF（Crash Modification Factor）來自文獻；本系統用少件 Δ 排序：\n"
                "Δ ≈ EB_annual · p · (1−CMF)，p＝工法適用事故型態占比。\n"
                "未做臺南前後校正 → 只協助「先修哪」，不是施工保證。"
            ),
        }
        reply = texts.get(topic_key, texts["eb"])
        reply = f"【{topic_label}】\n{reply}\n已打開並高亮側欄對應公式。"
    sel = f'[data-agent="{mark}"]' if mark != "nb" else '.side-algo [data-agent="nb"],.side-algo details'
    actions = [
        {"type": "navigate", "page": "/"},
        {"type": "open_algo", "mark": mark if mark != "overview" else "eb"},
        {"type": "spotlight", "selector": sel if mark != "overview" else '[data-agent="eb"]', "ms": 4500},
    ]
    if "已打開" not in reply and "已幫你打開" not in reply:
        reply = reply.rstrip() + "\n（公式錨點在版面①側欄；若你在②③會先切回①再高亮。）"
    return {
        "reply": reply,
        "facts": [{"label": "公式", "value": topic_label}],
        "ui_actions": actions,
    }


def _parse_city_district(message: str) -> tuple[dict | None, str | None]:
    """從文字抓縣市＋行政區，例如「新北市汐止區」「匯入高雄市三民區」。"""
    msg = (message or "").strip().replace("台", "臺")
    cities = list_cities().get("cities") or []
    # 長 label 優先
    ordered = sorted(cities, key=lambda c: -len(str(c.get("label") or "")))
    # 先比對全名，再比對簡稱；否則「嘉義縣」「新竹縣」會被同名的市搶走
    hits = [c for c in ordered if c.get("label") and str(c["label"]) in msg]
    if hits:
        hits = hits[:1]
        rest = msg.replace(str(hits[0]["label"]), "", 1)
    else:
        rest = msg
        for c in ordered:
            short = re.sub(r"[縣市]$", "", str(c.get("label") or ""))
            if len(short) >= 2 and short in msg:
                hits.append(c)
                rest = rest.replace(short, "", 1)
    if not hits:
        return None, None
    # 只接受該縣市實際存在的行政區（避免把「切到臺中市」當成區名）
    for c in hits:
        for d in sorted(_district_names(c), key=len, reverse=True):
            if d and (d in rest or d in msg.replace(str(c["label"]), "")):
                return c, d
    return hits[0], None


def _district_names(city: dict) -> list[str]:
    try:
        return list_districts(city["id"]).get("districts") or []
    except Exception:
        return []


def _districts_in_text(msg: str) -> tuple[str | None, list[dict]]:
    """文字裡最長的行政區名，以及擁有該區名的縣市。"""
    owners: dict[str, list[dict]] = {}
    for c in list_cities().get("cities") or []:
        for d in _district_names(c):
            if d and d in msg:
                owners.setdefault(d, []).append(c)
    if not owners:
        return None, []
    best = max(owners, key=len)
    return best, owners[best]


def _is_bare_place(msg: str) -> bool:
    """整句只有縣市／行政區名（例：新北市汐止區、汐止區）。"""
    text = re.sub(r"\s+", "", (msg or "").replace("台", "臺"))
    city, dist = _parse_city_district(text)
    if not city:
        dist, _ = _districts_in_text(text)
        return bool(dist) and text == dist
    for token in (str(city.get("label") or ""), re.sub(r"[縣市]$", "", str(city.get("label") or ""))):
        if token in text:
            text = text.replace(token, "", 1)
            break
    return text == (dist or "")


def _clean_road_token(raw: str) -> str | None:
    """從含雜訊片段取出真正路名（例：麼在中華路 → 中華路；加入大同路 → 大同路）。"""
    raw = (raw or "").strip()
    if not raw:
        return None
    cands: list[str] = []
    for i in range(len(raw)):
        m = re.match(r"([\u4e00-\u9fff]{2,4}(?:路|街|大道|巷|橋))", raw[i:])
        if not m:
            continue
        n = m.group(1)
        if n in {"公路", "道路", "鐵路", "捷運路"}:
            continue
        if _ROAD_BAD.search(n):
            continue
        if any(x in n for x in ("什麼", "為什", "有效", "緩解", "建設", "待轉", "代轉", "左轉", "加入", "納入")):
            continue
        # 開頭不該是介系／動詞／疑問殘字
        if n[0] in "在麼為的做會有請把向從到加入幫我跟和與及把將給":
            continue
        cands.append(n)
    if not cands:
        return None
    # 同結尾取最長；整體再取最後出現者（最靠近路名本體）
    return max(cands, key=lambda x: (len(x), cands.index(x)))


def _road_query_variants(road: str) -> list[str]:
    """大同路／大同街互通，提高命中。"""
    r = (road or "").strip()
    if not r:
        return []
    out = [r]
    if r.endswith("路") and len(r) >= 3:
        out.append(r[:-1] + "街")
    elif r.endswith("街") and len(r) >= 3:
        out.append(r[:-1] + "路")
    # 去重保序
    seen: set[str] = set()
    uniq = []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def _stem_road(road: str) -> str:
    r = (road or "").strip()
    for suf in ("大道", "路", "街", "巷", "橋"):
        if r.endswith(suf):
            return r[: -len(suf)]
    return r


def _find_places_for_roads(roads: list[str], *, limit_each: int = 6) -> list[dict]:
    """多路名找地點；若有交叉口同時含多路名則優先。"""
    if not roads:
        return []
    per_road: list[list[dict]] = []
    for road in roads:
        hits: list[dict] = []
        seen: set[str] = set()
        for q in _road_query_variants(road):
            for h in _search_places(q, limit=limit_each):
                name = str(h.get("name") or "")
                # 必須真的含查詢字（路／街皆可）
                ok = any(v in name for v in _road_query_variants(road)) or _stem_road(road) in name
                if not ok:
                    continue
                sid = str(h.get("segment_id") or "")
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                hits.append(h)
        per_road.append(hits)

    stems = [_stem_road(r) for r in roads if _stem_road(r)]
    joint: list[dict] = []
    if len(stems) >= 2:
        pool: dict[str, dict] = {}
        for hits in per_road:
            for h in hits:
                pool[str(h["segment_id"])] = h
        for h in pool.values():
            name = str(h.get("name") or "")
            if all(st in name for st in stems):
                joint.append(h)
        joint.sort(key=lambda x: -float(x.get("r") or 0))

    if joint:
        return joint[: max(2, len(roads))]

    # 各路各取最高風險一點（去重）
    picked: list[dict] = []
    seen2: set[str] = set()
    for hits in per_road:
        for h in hits:
            sid = str(h.get("segment_id") or "")
            if sid in seen2:
                continue
            seen2.add(sid)
            picked.append(h)
            break
    return picked


def _add_roads_to_construction(message: str, *, page: str) -> dict | None:
    """「加入大同路和永平街做建設」→ 對焦並加入建設選集。"""
    msg = message or ""
    want = (("加入" in msg or "納入" in msg or "幫我加" in msg) and "建設" in msg) or any(
        k in msg for k in ("加入建設", "納入建設", "一鍵建設", "做建設")
    )
    if not want:
        return None
    roads = _extract_road_names(msg)
    # 保底：常見路名直接掃
    for tip in ("大同路", "大同街", "永平街", "中華路", "南台街", "西勢路", "中正路", "中山路"):
        if tip in msg and tip not in roads:
            roads.append(tip)
    roads = roads[:6]
    if not roads:
        return None

    found = _find_places_for_roads(roads)
    if not found:
        return {
            "reply": (
                f"目前資料包找不到與「{'、'.join(roads)}」相符的路口／路段。"
                "可能實際路名是「街」不是「路」，或該區尚未計算。可換路名再試，或先匯入／開始計算。"
            ),
            "facts": [],
            "ui_actions": [{"type": "navigate", "page": "/traffic"}, {"type": "open_import"}],
        }

    lines = []
    facts = []
    actions: list[dict] = []
    if not str(page).startswith("/traffic"):
        actions.append({"type": "navigate", "page": "/traffic"})
        actions.append({"type": "set_flow_view", "view": "duo"})
    for i, h in enumerate(found[:5]):
        pub = _segment_public(h["segment_id"]) or {}
        lines.append(
            f"{i+1}. {h['name']}（{h['segment_id']}）｜r≈{float(h.get('r') or 0):.3f}"
            f"｜EB≈{float(pub.get('eb') or 0):.1f}"
        )
        facts.append({"label": h["name"][:14], "value": "已加入建設"})
        actions.append(
            {
                "type": "focus_segment",
                "segment_id": h["segment_id"],
                "name": h["name"],
                "animate": True,
                "delay_ms": 450 * i,
            }
        )
        actions.append({"type": "add_construction", "segment_id": h["segment_id"], "name": h["name"]})
    actions.append({"type": "spotlight", "selector": "#buildPlaces,#flowMaps,.flow-maps", "ms": 4000})

    miss = [r for r in roads if not any(_stem_road(r) in str(h.get("name") or "") for h in found)]
    miss_txt = f"\n（未精確對到：{'、'.join(miss)}；已用最相近交叉口）" if miss else ""
    reply = (
        f"已依「{'、'.join(roads)}」加入建設選集（共 {len(found)} 處），並切到版面②：\n"
        + "\n".join(lines)
        + miss_txt
        + "\n可在建設清單看到黃標；地圖會依序對焦。"
    )
    return {"reply": reply, "facts": facts, "ui_actions": actions}


def _extract_road_names(message: str) -> list[str]:
    text = message or ""
    names: list[str] = []
    for i in range(len(text)):
        m = _ROAD_RE.match(text, i)
        if not m:
            continue
        n = _clean_road_token(m.group(1))
        if n and n not in names:
            names.append(n)
    # 保底：整句再掃一次乾淨路名
    for m in re.finditer(r"[\u4e00-\u9fff]{2,4}(?:路|街|大道|巷|橋)", text):
        n = _clean_road_token(m.group(0))
        if n and n not in names:
            names.append(n)
    return names[:6]


def _places_tour(message: str, *, page: str) -> dict | None:
    """多路名 → 介紹＋切②＋地圖對焦／加入建設。"""
    # 「加入…做建設」改走 _add_roads_to_construction，避免誤加別路
    if (("加入" in message or "納入" in message) and "建設" in message) or "做建設" in message:
        return None
    roads = _extract_road_names(message)
    want_p2 = any(k in message for k in ("第二頁", "版面二", "版面②", "切到②", "車流", "回測", "介紹", "帶我", "導覽這"))
    want_focus = any(k in message for k in ("地圖", "定位", "對焦", "看看", "資料", "介紹", "帶我")) or want_p2
    if not roads:
        return None
    if not (want_p2 or want_focus or "和" in message or "與" in message or "、" in message):
        # 單一路名且無動作詞 → 交給一般搜尋
        if len(roads) == 1 and not any(k in message for k in ("看", "找", "查", "說明")):
            return None

    found = _find_places_for_roads(roads)
    missing = [r for r in roads if not any(_stem_road(r) in str(h.get("name") or "") for h in found)]

    if not found:
        return {
            "reply": f"目前資料包找不到：{'、'.join(roads)}。可先確認縣市／專案，或匯入該區事故後再算。",
            "facts": [],
            "ui_actions": [{"type": "open_import"}],
        }

    lines = []
    facts = []
    actions: list[dict] = []
    target_page = "/traffic" if want_p2 or "車流" in message or "回測" in message else page
    if target_page.startswith("/traffic") and not str(page).startswith("/traffic"):
        actions.append({"type": "navigate", "page": "/traffic"})
        actions.append({"type": "set_flow_view", "view": "duo"})
    elif not str(page).startswith("/") or page.startswith("/vision"):
        actions.append({"type": "navigate", "page": "/"})

    for i, h in enumerate(found[:4]):
        pub = _segment_public(h["segment_id"]) or {}
        lines.append(
            f"{i+1}. {h['name']}（{h['segment_id']}）"
            f"｜r≈{float(h.get('r') or 0):.3f}"
            f"｜EB≈{float(pub.get('eb') or 0):.1f}"
        )
        facts.append({"label": h["name"][:10], "value": f"r={float(h.get('r') or 0):.3f}"})
        actions.append(
            {
                "type": "focus_segment",
                "segment_id": h["segment_id"],
                "name": h["name"],
                "animate": True,
                "delay_ms": 600 * i,
            }
        )
        if target_page.startswith("/traffic"):
            actions.append({"type": "add_construction", "segment_id": h["segment_id"]})

    actions.append(
        {
            "type": "spotlight",
            "selector": "#map,.map-box,#flowMaps,.flow-maps",
            "ms": 3500,
        }
    )
    miss_txt = f"\n未找到：{'、'.join(missing)}。" if missing else ""
    where = "版面②車流／回測地圖" if target_page.startswith("/traffic") else "版面①風險地圖"
    reply = (
        f"找到 {len(found)} 處，帶你到{where}並對焦：\n"
        + "\n".join(lines)
        + miss_txt
        + "\n（會依序縮放地圖；②可看建設選集／施工前後）"
    )
    return {"reply": reply, "facts": facts, "ui_actions": actions}



def _shown_district(city_id: str, district: str | None) -> str | None:
    """切到該縣市後實際會顯示的行政區（未算過的區會退回該縣市已就緒的區）。"""
    from web.projects import find_ready_project_for_city

    if city_id == "tainan" and district in (None, "", "永康區"):
        return "永康區"
    hit = find_ready_project_for_city(city_id, district)
    return str(hit.get("district") or "") if hit else ("永康區" if city_id == "tainan" else None)


def _district_ask_reply(city: dict) -> dict:
    label = city.get("label") or city.get("id")
    try:
        dlist = list_districts(city["id"]).get("districts") or []
    except Exception:
        dlist = []
    sample = "、".join(dlist[:8]) + ("…" if len(dlist) > 8 else "")
    return {
        "reply": (
            f"要匯入／分析「{label}」的哪個行政區？\n"
            + (f"可選例如：{sample}\n" if sample else "")
            + f"請直接回覆行政區名稱，例如「{dlist[0] if dlist else '某某區'}」或「{label}某某區」。"
        ),
        "facts": [
            {"label": "縣市", "value": label},
            {"label": "下一步", "value": "請指定行政區"},
        ],
        "ui_actions": [
            {"type": "navigate", "page": "/"},
            {
                "type": "set_city",
                "city_id": city["id"],
                "district": "",
                "allow_unready": True,
                "reload": False,
            },
            {"type": "spotlight", "selector": "#cityBlock,#districtSelect", "ms": 4000},
        ],
    }


def _import_or_run_geo(message: str) -> dict | None:
    """匯入／計算＋縣市區 → 先問行政區，再切縣市並開匯入或開始計算。"""
    msg = (message or "").strip()
    want_import = any(k in msg for k in ("匯入", "上傳", "載入資料", "導入", "匯入資料"))
    want_run = any(k in msg for k in ("開始計算", "重算", "跑模型", "計算該區", "幫我算"))
    # 「計算高雄市三民區」也是開始計算；問「怎麼計算」則不是
    if "計算" in msg and not any(k in msg for k in ("怎麼", "如何", "多久", "什麼", "說明")):
        want_run = want_run or bool(_parse_city_district(msg)[1])
    # 純「匯入資料」：先問要哪個縣市／行政區
    if want_import and msg in {"匯入", "匯入資料", "上傳", "導入", "載入資料", "我要匯入"}:
        return {
            "reply": (
                "好，要匯入哪個縣市的哪個行政區？\n"
                "請用「縣市＋行政區」回覆，例如：\n"
                "• 新北市汐止區\n"
                "• 高雄市三民區\n"
                "• 臺中市西屯區\n"
                "確認後我會幫你切到該區並打開匯入區（CSV／Excel 需 lat/lon）。"
            ),
            "facts": [{"label": "下一步", "value": "請回覆縣市＋行政區"}],
            "ui_actions": [{"type": "navigate", "page": "/"}],
        }

    # 承接「請回覆縣市＋行政區」：純地名也當匯入
    looks_like_place_reply = _is_bare_place(msg)
    if looks_like_place_reply and not want_run and not any(
        k in msg for k in ("切到", "切換", "改成", "改為", "分析", "打開", "解釋", "建議", "公式")
    ):
        want_import = True

    if not (want_import or want_run or any(k in msg for k in ("切到", "切換", "改成", "改為", "分析", "打開"))):
        return None

    city, district = _parse_city_district(msg)
    if not city:
        # 只給行政區，例如「汐止區」
        only_dist, owners = _districts_in_text(msg.replace("台", "臺"))
        if only_dist:
            if len(owners) == 1:
                city, district = owners[0], only_dist
            elif want_import:
                return {
                    "reply": (
                        f"「{only_dist}」對應到多個或不明確縣市，"
                        f"請改寫成「縣市＋行政區」，例如「{owners[0]['label']}{only_dist}」。"
                    ),
                    "facts": [],
                    "ui_actions": [],
                }
        if not city:
            if want_import:
                return {
                    "reply": (
                        "還需要縣市與行政區才能匯入。\n"
                        "請回覆例如「新北市汐止區」或「高雄市三民區」。"
                    ),
                    "facts": [{"label": "下一步", "value": "請回覆縣市＋行政區"}],
                    "ui_actions": [{"type": "navigate", "page": "/"}],
                }
            return None

    label = city.get("label") or city.get("id")
    ready = bool(city.get("ready"))

    # 有縣市但沒行政區：先問行政區（匯入／計算都建議指定區）
    if (want_import or want_run) and not district:
        return _district_ask_reply(city)

    actions: list[dict] = [
        {"type": "navigate", "page": "/"},
        {
            "type": "set_city",
            "city_id": city["id"],
            "district": district or "",
            "allow_unready": True,
            "reload": False,
        },
        {"type": "set_district", "district": district or ""},
    ]
    facts = [
        {"label": "縣市", "value": label},
        {"label": "行政區", "value": district or "（全市／未指定）"},
    ]
    if not (want_run or want_import):
        # 單純切換：整頁重載，地圖與資料才會一起換
        actions[1]["reload"] = True
    if want_run or (want_import and "計算" in msg):
        actions.append(
            {
                "type": "start_city_run",
                "city_id": city["id"],
                "district": district or "",
                "train_years": ["112", "113"],
                "predict_year": "115",
            }
        )
        actions.append({"type": "spotlight", "selector": "#cityBlock,.job-progress,#btnCityRun", "ms": 5000})
        reply = (
            f"已設定 {label}"
            + (f"／{district}" if district else "")
            + "，並啟動「開始計算」（訓練 110–113，114 只當答案）。"
            "側欄會顯示進度；完成後可切專案看地圖。若要用自己的 CSV，可再說「匯入資料」。"
        )
    elif want_import:
        actions.append({"type": "open_import"})
        actions.append({"type": "spotlight", "selector": "#projectBlock,#importFile,#btnImport", "ms": 4500})
        reply = (
            f"已幫你切到 {label}"
            + (f"／{district}" if district else "")
            + "，並打開匯入區。\n"
            "請選擇事故 CSV／Excel（需 lat/lon）後按「匯入」；"
            "完成後跟我說「開始計算」或按側欄按鈕。"
        )
    else:
        actions.append({"type": "spotlight", "selector": "#cityBlock,#citySelect", "ms": 3500})
        reply = (
            f"已切到 {label}"
            + (f"／{district}" if district else "")
            + ("（就緒）" if ready else "（未就緒：可匯入或開始計算）")
            + "。"
        )
        shown = _shown_district(str(city["id"]), district)
        if district and shown and shown != district:
            reply += f"\n注意：{district}尚未計算，目前先顯示已就緒的「{shown}」；可說「計算{label}{district}」。"
        if not ready:
            actions.append({"type": "open_import"})
    return {"reply": reply, "facts": facts, "ui_actions": actions}


def rule_chat(
    message: str,
    selected_segment_id: str | None = None,
    *,
    page: str = "/",
    active_project_id: str | None = None,
    city_id: str | None = None,
    layers: dict | None = None,
) -> dict:
    """無 LLM 或關鍵字捷徑。"""
    msg = (message or "").strip()
    low = msg.lower()
    proj = _project_context(active_project_id)

    if any(k in msg for k in ("本頁", "這個版面", "在做什麼", "說明版面")):
        return _page_help(page)

    # 誠實卡捷徑須先於 FAQ「限制」關鍵字，否則會被通用限制文案吃掉且不開卡
    if any(k in msg for k in ("誠實限制", "誠實卡", "限制卡", "決策原型限制", "無AADT", "無 aadt")):
        return {
            "reply": (
                "【決策原型限制｜可口述】本系統是決策原型，不是施工保證：\n"
                "1) 無全市 AADT → 不能算每輛車的風險，只能比地點的期望件數\n"
                "2) CMF 未做臺南前後校正 → 只協助排序\n"
                "3) 訓練期件數＜5 → 不解讀工法\n"
                "4) 影像／假車流是延伸 demo，主模型仍是 NB＋EB\n"
                "已為你打開側欄「決策原型限制」。"
            ),
            "facts": [
                {"label": "AADT", "value": "無"},
                {"label": "CMF", "value": "未本地校正"},
                {"label": "件數＜5", "value": "不解讀"},
            ],
            "ui_actions": [
                {"type": "navigate", "page": "/"},
                {"type": "open_honesty"},
                {"type": "spotlight", "selector": "#honestyCard", "ms": 4800},
            ],
        }

    if any(k in msg for k in ("施工前假車流", "施工前車流", "看施工前")):
        return {
            "reply": "切到施工前假車流。",
            "facts": [{"label": "視圖", "value": "施工前"}],
            "ui_actions": [
                {"type": "navigate", "page": "/traffic"},
                {"type": "set_flow_view", "view": "before"},
            ],
        }
    if any(k in msg for k in ("施工後假車流", "施工後車流", "看施工後")):
        return {
            "reply": "切到施工後假車流。",
            "facts": [{"label": "視圖", "value": "施工後"}],
            "ui_actions": [
                {"type": "navigate", "page": "/traffic"},
                {"type": "set_flow_view", "view": "after"},
            ],
        }
    if any(k in msg for k in ("前後並陳", "車流前後", "前後對照")):
        return {
            "reply": "切到施工前後並陳。",
            "facts": [{"label": "視圖", "value": "前後並陳"}],
            "ui_actions": [
                {"type": "navigate", "page": "/traffic"},
                {"type": "set_flow_view", "view": "duo"},
            ],
        }

    faq = _knowledge_faq(msg)
    if faq:
        return faq

    # 公式／算法解釋（文字→側欄高亮動畫）
    if any(
        k in msg or k in low
        for k in (
            "公式",
            "解釋公式",
            "算法說明",
            "什麼是EB",
            "什麼是PSI",
            "什麼是CMF",
            "EB公式",
            "PSI公式",
            "CMF公式",
            "empirical bayes",
        )
    ) or (low.strip() in {"eb", "psi", "cmf", "capture", "r"}):
        return _explain_formula(msg)

    # 匯入／計算縣市區（文字→設縣市＋開匯入或開始計算）
    geo = _import_or_run_geo(msg)
    if geo:
        return geo

    # 明確「加入ＸＹ做建設」→ 依路名加入選集（優先於一般導覽）
    add_build = _add_roads_to_construction(msg, page=page)
    if add_build:
        return add_build

    # 多路名導覽（文字→切②／地圖對焦／加入建設）
    tour = _places_tour(msg, page=page)
    if tour:
        return tour

    if any(
        k in msg
        for k in (
            "完整導覽",
            "開始導覽",
            "評審30秒",
            "評審 30",
            "評審劇本",
            "演示劇本",
            "導覽",
            "教學",
            "怎麼用",
            "如何使用",
            "使用說明",
            "新手",
            "引導",
            "tour",
            "操作說明",
        )
    ):
        return {
            "reply": _to_traditional(
                "開始完整導覽：01＝版面①重點 → 02＝版面②呈現／回測 → 03＝版面③影像 Demo。"
                "會跨頁接續；每步按「下一步」或「試做這步」。"
            ),
            "facts": [
                {"label": "01", "value": "①重點頁"},
                {"label": "02", "value": "②呈現頁"},
                {"label": "03", "value": "③Demo頁"},
            ],
            "ui_actions": [{"type": "start_tour"}],
        }

    if any(k in msg for k in ("解釋此地", "解釋這", "這條路", "路段資訊", "發生什麼", "說明此地", "為什麼高風險")):
        return explain_segment(selected_segment_id)
    if any(k in msg for k in ("建議改善", "如何改善", "怎麼改", "建議修改", "工法建議")):
        return suggest_treatment(selected_segment_id)
    if any(k in msg for k in ("漏網", "定位漏網")):
        m = missed_public()
        out = explain_segment(m.get("segment_id"))
        out["reply"] = (m.get("story") or "") + "\n\n" + out.get("reply", "")
        return out
    if any(k in msg for k in ("第二示範", "臺北中山", "台北中山", "換縣市示範")):
        return {
            "reply": "切到第二示範區：臺北市中山區（預載專案）。證明可換縣市／專案，不是只鎖永康。",
            "facts": [{"label": "示範②", "value": "臺北中山"}],
            "ui_actions": [{"type": "set_city", "city_id": "taipei", "district": "中山區"}],
        }
    if any(k in msg for k in ("規則到通報", "規則→通報", "通報文案")):
        return {
            "reply": (
                "【一條規則→通報文案】\n"
                "人車衝突每次 +3；分數≥9→高。播到事故當下或按「產生通報文案」，"
                "會產出可口述的模擬通報稿（只寫 log，非真 110）。這是③延伸 demo，不是主模型。"
            ),
            "facts": [
                {"label": "規則", "value": "衝突+3／≥9高"},
                {"label": "輸出", "value": "模擬通報稿"},
            ],
            "ui_actions": [
                {"type": "navigate", "page": "/vision"},
                {"type": "spotlight", "selector": "#ruleStoryPanel,#alertCopyBox", "ms": 5000},
            ],
        }
    if any(k in msg for k in ("解釋Capture", "解釋 capture", "Capture@10%", "什麼是Capture")) or (
        ("capture" in low or "涵蓋" in msg) and "回測" not in msg
    ):
        reply, facts = _capture_facts()
        return {
            "reply": reply + "\n①地圖上方有摘要晶片；要講曲線請到②（或說「回測」）。",
            "facts": facts,
            "ui_actions": [
                {"type": "spotlight", "selector": "#mapCaptureChip,#budgetSense,#sideCapture,#capMetrics", "ms": 4800},
                {"type": "open_algo", "mark": "capture"},
            ],
        }
    if "回測" in msg:
        reply, facts = _capture_facts()
        return {"reply": reply, "facts": facts, "ui_actions": [{"type": "navigate", "page": "/traffic"}]}
    if "匯入" in msg or "上傳" in msg:
        return {
            "reply": "請在側欄「專案資料夾」選擇或新建專案，選事故／施工後上傳 CSV（需 lat/lon）。可篩選啟用／刪除列；不改原永康檔。",
            "facts": [{"label": "專案", "value": (proj or {}).get("name") or "尚未選擇"}],
            "ui_actions": [{"type": "open_import"}],
        }
    if "專案" in msg:
        try:
            from web.projects import list_projects

            plist = list_projects().get("projects") or []
            lines = [f"- {p['name']}（{p.get('status')}{'／就緒' if p.get('pack_ready') else ''}）" for p in plist[:12]]
            return {
                "reply": "專案資料夾（可切換／整包刪）：\n" + ("\n".join(lines) or "（尚無）") + "\n可說「切到某某專案」或按側欄選單。",
                "facts": [{"label": "作用中", "value": (proj or {}).get("name") or "無"}],
                "ui_actions": [],
            }
        except Exception:
            pass
    if "預算" in msg or "1000" in msg or "5000" in msg or ("建設" in msg and "加入" not in msg and "匯入" not in msg):
        tier = 5000 if ("示範" in msg or "5000" in msg) else 1000
        m = re.search(r"(\d{3,})", msg.replace(",", "").replace("，", ""))
        if m:
            tier = int(m.group(1))
            # 可用範圍 100–10,000 萬（1 億）
            tier = max(100, min(10_000, tier))
        stay = "示範" in msg or "5000" in msg or page in ("/", "")
        actions = [{"type": "set_budget_tier", "tier": tier}]
        if not stay:
            actions.insert(0, {"type": "navigate", "page": "/traffic"})
        else:
            actions.append({"type": "spotlight", "selector": "#budgetTable,#budgetSense", "ms": 4000})
        return {
            "reply": (
                f"已切到預算約 {tier} 萬"
                + ("（示範檔位，地圖綠框與清單同步）。" if stay else "，並載入建設方案（可到②看施工前後）。")
            ),
            "facts": [{"label": "預算檔", "value": f"{tier} 萬"}],
            "ui_actions": actions,
        }
    if "加入建設" in msg or "納入建設" in msg or "一鍵建設" in msg:
        # 若句中有路名，上面 _add_roads_to_construction 已處理；此處僅「目前選取」
        if not selected_segment_id:
            return {
                "reply": "請先選地點，或直接說「加入大同路和永平街做建設」。",
                "facts": [],
                "ui_actions": [],
            }
        pub = _segment_public(selected_segment_id) or {}
        return {
            "reply": f"已把「{pub.get('name') or selected_segment_id}」加入建設選集（請到版面②看假車流前後）。",
            "facts": [{"label": "地點", "value": pub.get("name") or selected_segment_id}],
            "ui_actions": [
                {"type": "navigate", "page": "/traffic"},
                {
                    "type": "add_construction",
                    "segment_id": selected_segment_id,
                    "name": pub.get("name"),
                },
            ],
        }
    if any(k in msg for k in ("切到③", "版面三", "影像頁")):
        return {"reply": "幫你切到版面③（影像）。", "facts": [], "ui_actions": [{"type": "navigate", "page": "/vision"}]}
    if any(k in msg for k in ("切到②", "版面二", "車流", "回測頁")):
        return {"reply": "幫你切到版面②（車流／回測）。", "facts": [], "ui_actions": [{"type": "navigate", "page": "/traffic"}]}
    if any(k in msg for k in ("切到①", "版面一", "主頁")):
        return {"reply": "幫你回版面①。", "facts": [], "ui_actions": [{"type": "navigate", "page": "/"}]}

    if any(k in msg for k in ("行人層", "機車層", "夜間層", "學校層")):
        key = "ped" if "行人" in msg else "moto" if "機車" in msg else "night" if "夜間" in msg else "school"
        return {
            "reply": f"幫你切換圖層篩選：{key}。",
            "facts": [],
            "ui_actions": [{"type": "navigate", "page": "/"}, {"type": "toggle_layer", "id": key, "value": True}],
        }

    if "縣市" in msg or "切市" in msg or "計算" in msg or any(
        k in msg for k in ("高雄", "臺北", "台北", "台中", "臺中", "全台")
    ):
        cities = list_cities()
        lines = [f"- {c['label']}（{'就緒' if c['ready'] else '未就緒｜可計算'}）" for c in cities["cities"][:8]]
        # try switch ready city by name
        actions: list[dict] = []
        for c in cities["cities"]:
            lab = c["label"]
            if lab in msg or lab.replace("臺", "台") in msg:
                if c["ready"]:
                    actions.append({"type": "set_city", "city_id": c["id"]})
                    return {
                        "reply": f"切換到 {lab}。",
                        "facts": [{"label": "縣市", "value": lab}],
                        "ui_actions": actions,
                    }
                return {
                    "reply": f"{lab} 尚未就緒。請在側欄勾選訓練年（112–114）、預測年 115，按「開始計算」；若無該縣 raw 資料請先匯入事故 CSV。",
                    "facts": [{"label": "狀態", "value": c.get("note") or "未就緒"}],
                    "ui_actions": [{"type": "open_import"}],
                }
        return {
            "reply": "目前同時只能分析一個市。可選（前幾筆）：\n"
            + "\n".join(lines)
            + "\n未就緒：用側欄「開始計算」或匯入事故。",
            "facts": [{"label": "目前", "value": get_active_city().get("label")}],
            "ui_actions": [],
        }

    # 路名搜尋
    if len(msg) >= 2 and not msg.startswith("幫"):
        hits = _search_places(msg, limit=5)
        if hits and any(msg in h["name"] or msg in h["segment_id"] for h in hits):
            top = hits[0]
            out = explain_segment(top["segment_id"])
            if len(hits) > 1:
                out["reply"] = f"找到相近地點，先說明「{top['name']}」。\n\n" + out["reply"]
            return out

    city = get_active_city()
    return {
        "reply": (
            f"我是路口風險助手（目前：{city.get('label')}／{city.get('focus_label')}）。\n"
            f"專案：{(proj or {}).get('name') or '內建包'}。\n"
            "可以：解釋此地、建議改善、Capture／漏網、加入建設、切換①②③、"
            "開匯入、說明縣市計算（112–114→115）。\n"
            "我只操作既有控制項，不改版面結構。"
        ),
        "facts": [
            {"label": "縣市", "value": city.get("label") or "—"},
            {"label": "專案", "value": (proj or {}).get("name") or "無"},
        ],
        "ui_actions": [],
    }


# 本機 Ollama：優先 Llama-3-14B；若無則退回 Llama 8B（官方無 7B，最接近）
_OLLAMA_HOST = (os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
_PREFERRED_MODELS = [
    os.environ.get("OPENAI_MODEL") or "",
    os.environ.get("OLLAMA_MODEL") or "",
    "vanilj/llama-3-14b-instruct-v1:Q4_K_M",
    "vanilj/llama-3-14b-instruct-v1",
    "llama3.1:8b",
    "llama3:8b",
    "llama3:latest",
    "llama3.2:3b",
]


def _ollama_tags() -> list[str]:
    try:
        r = requests.get(f"{_OLLAMA_HOST}/api/tags", timeout=2.5)
        r.raise_for_status()
        return [str(m.get("name") or "") for m in (r.json().get("models") or []) if m.get("name")]
    except Exception:
        return []


def _pick_ollama_model(installed: list[str] | None = None) -> str | None:
    names = installed if installed is not None else _ollama_tags()
    if not names:
        return None
    lower = {n.lower(): n for n in names}
    for pref in _PREFERRED_MODELS:
        p = (pref or "").strip()
        if not p:
            continue
        if p in names:
            return p
        if p.lower() in lower:
            return lower[p.lower()]
        # 前綴／tag 模糊
        for n in names:
            if n == p or n.startswith(p + ":") or p in n:
                return n
    return names[0]


def _llm_config() -> dict | None:
    """回傳 {base_url, api_key, model, provider}；本機 Ollama 免金鑰。"""
    forced_base = (os.environ.get("OPENAI_BASE_URL") or "").rstrip("/")
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("AGENT_API_KEY") or ""
    model_env = (os.environ.get("OPENAI_MODEL") or os.environ.get("OLLAMA_MODEL") or "").strip()

    # 1) 明確指向非 Ollama 的 OpenAI 相容端點
    if forced_base and "11434" not in forced_base and api_key:
        return {
            "base_url": forced_base,
            "api_key": api_key,
            "model": model_env or "gpt-4o-mini",
            "provider": "openai_compat",
        }

    # 2) 本機 Ollama
    installed = _ollama_tags()
    model = _pick_ollama_model(installed)
    if model:
        return {
            "base_url": f"{_OLLAMA_HOST}/v1",
            "api_key": api_key or "ollama",
            "model": model,
            "provider": "ollama",
        }

    # 3) 純雲端
    if api_key:
        return {
            "base_url": forced_base or "https://api.openai.com/v1",
            "api_key": api_key,
            "model": model_env or "gpt-4o-mini",
            "provider": "openai",
        }
    return None


def _llm_available() -> bool:
    return _llm_config() is not None


def llm_status() -> dict:
    cfg = _llm_config()
    installed = _ollama_tags() if cfg and cfg.get("provider") == "ollama" else []
    return {
        "ok": bool(cfg),
        "provider": (cfg or {}).get("provider"),
        "model": (cfg or {}).get("model"),
        "base_url": (cfg or {}).get("base_url"),
        "ollama_host": _OLLAMA_HOST,
        "ollama_models": installed[:20],
    }


_ALLOWED_ACTION_TYPES = {
    "navigate",
    "focus_segment",
    "toggle_layer",
    "set_layer",
    "set_budget_tier",
    "set_flow_view",
    "open_import",
    "add_construction",
    "remove_construction",
    "set_construction",
    "set_city",
    "set_district",
    "set_project",
    "start_tour",
    "start_city_run",
    "open_algo",
    "open_honesty",
    "spotlight",
    "scroll_to",
}


def _to_traditional(text: str) -> str:
    """強制轉臺灣繁體，避免 Llama 回簡體。"""
    if not text:
        return text
    out = text
    try:
        import zhconv

        out = zhconv.convert(text, "zh-tw")
    except Exception:
        for a, b in [
            ("软件", "軟體"),
            ("信息", "資訊"),
            ("数据", "資料"),
            ("项目", "專案"),
            ("网络", "網路"),
            ("设置", "設定"),
            ("按钮", "按鈕"),
            ("页面", "頁面"),
            ("当前", "目前"),
            ("选择", "選擇"),
            ("打开", "打開"),
            ("关闭", "關閉"),
            ("开始", "開始"),
            ("默认", "預設"),
            ("视频", "影片"),
            ("图像", "影像"),
            ("风险", "風險"),
            ("预算", "預算"),
            ("导入", "匯入"),
            ("导出", "匯出"),
            ("里面", "裡面"),
        ]:
            out = out.replace(a, b)
    # 臺灣用詞微調
    for a, b in (("當前", "目前"), ("軟件", "軟體"), ("默認", "預設"), ("視頻", "影片")):
        out = out.replace(a, b)
    return out


def _sanitize_actions(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for a in raw:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type") or "").strip()
        if t not in _ALLOWED_ACTION_TYPES:
            continue
        clean: dict[str, Any] = {"type": t}
        for k in (
            "page",
            "segment_id",
            "id",
            "layer",
            "value",
            "tier",
            "view",
            "city_id",
            "project_id",
            "segment_ids",
            "district",
            "allow_unready",
            "reload",
            "selector",
            "mark",
            "ms",
            "delay_ms",
            "animate",
            "name",
            "train_years",
            "predict_year",
        ):
            if k in a and a[k] is not None:
                clean[k] = a[k]
        if t == "navigate":
            page = str(clean.get("page") or "")
            if page not in {"/", "/traffic", "/vision"}:
                continue
        if t == "toggle_layer" and not clean.get("id"):
            continue
        if t in {"focus_segment", "add_construction"} and not clean.get("segment_id"):
            continue
        if t == "set_city" and not clean.get("city_id"):
            continue
        if t == "start_city_run" and not clean.get("city_id"):
            continue
        out.append(clean)
    return out[:14]


def _strip_think(text: str) -> str:
    t = text or ""
    t = re.sub(r"<think>[\s\S]*?</think>", "", t, flags=re.I)
    t = re.sub(r"<thinking>[\s\S]*?</thinking>", "", t, flags=re.I)
    return t.strip()


def _parse_llm_payload(text: str) -> tuple[str, list[dict]]:
    """接受純文字或 JSON {reply, ui_actions}。"""
    t = _strip_think(text)
    if not t:
        return "", []
    # 嘗試抓 JSON 物件
    blob = t
    if "```" in blob:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", blob)
        if m:
            blob = m.group(1).strip()
    if blob.startswith("{") or '"reply"' in blob:
        try:
            start = blob.find("{")
            end = blob.rfind("}")
            if start >= 0 and end > start:
                data = json.loads(blob[start : end + 1])
                if isinstance(data, dict):
                    reply = str(data.get("reply") or data.get("message") or data.get("content") or "").strip()
                    actions = _sanitize_actions(data.get("ui_actions") or data.get("actions") or [])
                    if reply:
                        return reply, actions
        except Exception:
            pass
    return t, []


def _merge_actions(base_actions: list | None, llm_actions: list[dict]) -> list[dict]:
    merged: list[dict] = []
    seen: set[str] = set()

    def key(a: dict) -> str:
        return json.dumps(a, sort_keys=True, ensure_ascii=False)

    for a in list(base_actions or []) + list(llm_actions or []):
        if not isinstance(a, dict):
            continue
        k = key(a)
        if k in seen:
            continue
        seen.add(k)
        merged.append(a)
    # navigate 若與目前無關可保留；去重同 type+page
    return merged[:10]


def _llm_enhance(
    message: str,
    base: dict,
    selected_segment_id: str | None,
    *,
    page: str,
    proj: dict | None,
    layers: dict | None = None,
) -> dict:
    cfg = _llm_config()
    if not cfg:
        return {**base, "llm": False, "llm_error": "找不到本機 Ollama 或 API 金鑰"}

    system = (
        "你是臺灣路口風險系統的操作助理，必須使用「臺灣繁體中文」回答（不可用簡體字，"
        "例如用「軟體／資訊／裡面／設定／按鈕／專案／匯入」，不用「软件／信息／里面／设置／按钮／项目／导入」）。\n"
        "固定知識（答年分／資料題必用）：\n"
        f"• {_train_label()}＝訓練／特徵年真實事故，用來建模與排序；①的「模型預期風險」也來於此。\n"
        "• 114＝回測答案年真實事故，不進①訓練；②左預測、右114真實對照。\n"
        "• 115＝預設向前預測年。不可把114當訓練答案否則洩漏。\n"
        "規則：\n"
        "1) 優先直接回答使用者問題；draft_reply 若只是自我介紹罐頭，請忽略並改答問題。\n"
        "2) 只用提供的 facts／segment／knowledge 事實，不可捏造件數或保證減量。\n"
        "3) 一次只能一市；CMF／改善非保證；樣本不足不解讀工法。\n"
        "4) 語氣清楚、口語友善；教學／導覽可加 {\"type\":\"start_tour\"}。\n"
        "5) 必須只輸出一個 JSON 物件（不要 markdown），格式：\n"
        '{"reply":"給使用者看的繁體中文回答","ui_actions":[...]}。\n'
        "ui_actions 可用 type：\n"
        '- {"type":"navigate","page":"/"|"/traffic"|"/vision"}\n'
        '- {"type":"focus_segment","segment_id":"...","animate":true}\n'
        '- {"type":"toggle_layer","id":"layer|ped|moto|night|school|ix|seg","value":true|false}\n'
        '- {"type":"set_budget_tier","tier":100|1000|10000}\n'
        '- {"type":"set_flow_view","view":"before"|"after"|"duo"}\n'
        '- {"type":"open_import"}\n'
        '- {"type":"add_construction","segment_id":"..."}\n'
        '- {"type":"set_city","city_id":"...","district":"...","allow_unready":true,"reload":false}\n'
        '- {"type":"set_district","district":"..."}\n'
        '- {"type":"start_city_run","city_id":"...","district":"...","train_years":["112","113"],"predict_year":"115"}\n'
        '- {"type":"open_algo","mark":"eb|psi|r|capture|cmf"}\n'
        '- {"type":"spotlight","selector":"CSS選擇器","ms":3500}\n'
        '- {"type":"start_tour"}\n'
        "使用者若提到路名＋第二頁／地圖：navigate /traffic 並 focus_segment／add_construction。\n"
        "若提到匯入某縣市區：set_city＋set_district＋open_import 或 start_city_run。\n"
        "若問公式：open_algo＋spotlight。\n"
        "不要改版面結構；不要輸出 JSON 以外的文字。"
    )
    draft = str(base.get("reply") or "")
    generic = draft.startswith("我是路口風險助手")
    user_payload = json.dumps(
        {
            "question": message,
            "page": page,
            "selected_segment_id": selected_segment_id,
            "layers": layers or {},
            "draft_reply": None if generic else draft,
            "draft_is_generic_fallback": generic,
            "instruction": "請用繁體中文完整回答 question；若與年分／預測／114有關，用固定知識說明。",
            "draft_ui_actions": base.get("ui_actions") or [],
            "facts": base.get("facts"),
            "segment": base.get("segment"),
            "city": get_active_city(),
            "project": proj,
            "knowledge": {
                "y112_y113": "訓練／特徵年真實事故；建模與①預測風險來源",
                "model_pred": f"由{_train_label()}訓練得到的預期風險／EB，不是114答案",
                "y114": "回測答案年真實事故；只在②對照；不進①訓練",
                "y115": "預設向前預測年",
                "leak": "114進訓練會標籤洩漏、Capture虛高",
                "rank": "r(新模型=每處年化EB；舊算法專案=EB/L) → 型態+CMF → 預算內效益/成本",
                "limits": "無全市AADT；CMF未本地校正；樣本<5不解讀工法；YOLO/假車流非主模型",
                "pages": "①主作品 ②回測+假車流 ③YOLO延伸",
            },
        },
        ensure_ascii=False,
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_payload},
    ]
    try:
        text = ""
        if cfg.get("provider") == "ollama":
            # 原生 Ollama API 較穩（OpenAI 相容層偶發 500）
            r = requests.post(
                f"{_OLLAMA_HOST}/api/chat",
                json={
                    "model": cfg["model"],
                    "messages": messages,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": 0.2, "num_predict": 700},
                },
                timeout=180,
            )
            if r.status_code >= 400:
                # 後備：OpenAI 相容
                r2 = requests.post(
                    f"{cfg['base_url']}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {cfg['api_key']}",
                        "Content-Type": "application/json",
                    },
                    json={"model": cfg["model"], "messages": messages, "temperature": 0.2},
                    timeout=180,
                )
                r2.raise_for_status()
                text = (r2.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
            else:
                r.raise_for_status()
                msg_o = r.json().get("message") or {}
                text = str(msg_o.get("content") or "")
        else:
            r = requests.post(
                f"{cfg['base_url']}/chat/completions",
                headers={
                    "Authorization": f"Bearer {cfg['api_key']}",
                    "Content-Type": "application/json",
                },
                json={"model": cfg["model"], "messages": messages, "temperature": 0.2},
                timeout=120,
            )
            r.raise_for_status()
            text = (r.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
        reply, actions = _parse_llm_payload(text)
        if reply:
            reply = _to_traditional(reply)
            # 若模型跑去英文，退回規則草稿（保持繁中介面）
            draft = str(base.get("reply") or "")
            ascii_ratio = (sum(1 for c in reply if ord(c) < 128) / max(len(reply), 1))
            if ascii_ratio > 0.72 and draft and any("\u4e00" <= c <= "\u9fff" for c in draft):
                reply = _to_traditional(draft)
                actions = _merge_actions(base.get("ui_actions"), actions)
                base = {
                    **base,
                    "reply": reply,
                    "ui_actions": actions,
                    "llm": True,
                    "llm_fallback_zh": True,
                    "llm_model": cfg["model"],
                    "llm_provider": cfg["provider"],
                }
            else:
                base = {
                    **base,
                    "reply": reply,
                    "ui_actions": _merge_actions(base.get("ui_actions"), actions),
                    "llm": True,
                    "llm_model": cfg["model"],
                    "llm_provider": cfg["provider"],
                }
        else:
            base = {
                **base,
                "llm": False,
                "llm_error": "模型未回傳可用文字",
                "llm_model": cfg["model"],
            }
    except Exception as e:
        base = {
            **base,
            "llm": False,
            "llm_error": str(e)[:160],
            "llm_model": cfg.get("model"),
            "llm_provider": cfg.get("provider"),
        }
    return base


def chat(
    message: str,
    *,
    selected_segment_id: str | None = None,
    page: str = "/",
    active_project_id: str | None = None,
    city_id: str | None = None,
    layers: dict | None = None,
) -> dict:
    msg = (message or "").strip()
    if not msg:
        return {"reply": "請輸入問題，或按「解釋此地／建議改善」。", "facts": [], "ui_actions": []}

    proj = _project_context(active_project_id)
    # 問題裡的路名優先於「目前選取」（避免問中華路卻回西勢路）
    resolved_id = _resolve_segment_id_from_message(msg, selected_segment_id)
    why_tx = any(k in msg for k in ("為什麼", "為何", "怎麼會", "有效", "有用", "緩解"))
    about_tx = any(k in msg for k in ("待轉", "代轉", "左轉", "建設", "工法", "改善", "CMF", "cmf"))
    low_triggers_explain = any(k in msg for k in ("解釋此地", "發生什麼", "路段資訊", "說明此地"))
    low_triggers_suggest = any(k in msg for k in ("建議改善", "如何改善", "怎麼改", "建議修改")) and not why_tx

    faq = _knowledge_faq(msg)
    if faq:
        base = faq
    elif why_tx and about_tx:
        base = why_treatment_helps(resolved_id, msg)
    elif low_triggers_explain and resolved_id and "capture" not in msg.lower() and "本頁" not in msg:
        base = explain_segment(resolved_id)
    elif low_triggers_suggest and resolved_id:
        base = suggest_treatment(resolved_id)
    else:
        base = rule_chat(
            msg,
            resolved_id or selected_segment_id,
            page=page,
            active_project_id=active_project_id,
            city_id=city_id,
            layers=layers,
        )

    action_types = {
        str(a.get("type") or "")
        for a in (base.get("ui_actions") or [])
        if isinstance(a, dict)
    }
    # 明確操作／導覽／公式／匯入計算：走規則即可，避免 14B 拖慢
    skip_llm = bool(
        action_types
        & {
            "start_tour",
            "navigate",
            "focus_segment",
            "open_import",
            "open_algo",
            "set_city",
            "set_district",
            "start_city_run",
            "spotlight",
            "add_construction",
        }
    ) or any(
        k in msg
        for k in (
            "導覽",
            "教學",
            "怎麼用",
            "如何使用",
            "使用說明",
            "新手",
            "引導",
            "本頁",
            "這個版面",
            "在做什麼",
            "說明版面",
            "公式",
            "匯入",
            "開始計算",
            "切到②",
            "切到③",
            "切到①",
            "為什麼",
            "為何",
            "待轉",
            "代轉",
            "左轉",
            "緩解",
            "112",
            "113",
            "114",
            "115",
            "代表什麼",
            "預測資料",
            "實際資料",
            "回測",
            "答案年",
            "特徵年",
            "常見問題",
            "常問",
            "洩漏",
            "限制",
            "預算怎麼",
            "建設優先",
            "假車流",
            "YOLO",
            "怎麼匯入",
            "計算多久",
            "三版面",
            "系統在做",
            "漏網是什麼",
        )
    )
    # 知識 FAQ／工法說明已完整 → 不經 LLM；其餘開放題才用 LLM 補答
    fact0 = str((base.get("facts") or [{}])[0].get("label") or "")
    is_faq = bool(faq) or fact0 in {
        "訓練年",
        "公式",
        "目錄",
        "主模型",
        "防洩漏",
        "類型",
        "Capture@10% 模型",
        "主軸",
        "漏網",
        "分母",
        "匯入",
        "②車流",
        "對準型態",
        "對照",
        "入口",
    }
    if is_faq:
        skip_llm = True
    if _llm_available() and not skip_llm:
        base = _llm_enhance(
            msg,
            base,
            resolved_id or selected_segment_id,
            page=page,
            proj=proj,
            layers=layers,
        )
        # 若仍是罐頭自我介紹，改回知識／規則兜底，避免「什麼都答不好」
        if str(base.get("reply") or "").startswith("我是路口風險助手"):
            again = _knowledge_faq(msg) or _page_help(page)
            if again and not str(again.get("reply") or "").startswith("我是路口風險助手"):
                base = {**base, **again, "llm_fallback_faq": True}

    base.setdefault("facts", [])
    base.setdefault("ui_actions", [])
    if base.get("reply"):
        base["reply"] = _to_traditional(str(base["reply"]))
    base["page"] = page
    base["city"] = get_active_city()
    base["project"] = proj
    st = llm_status()
    base["llm_status"] = {"ok": st["ok"], "provider": st["provider"], "model": st["model"]}
    if "segment" in base:
        seg = base.pop("segment") or {}
        base["segment_id"] = seg.get("segment_id")
        base["segment_name"] = seg.get("name")
    return base
