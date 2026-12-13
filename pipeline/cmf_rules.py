"""工法與原因判斷規則：內建永康（notebooks/05）與縣市專案（city_run）共用同一套。"""

from __future__ import annotations

import pandas as pd

REASON_COLS = ["pct_night", "pct_pedestrian", "pct_motorcycle", "pct_no_signal", "pct_poor_sight"]

# 成本標為假設相對等級；金額僅示意。
# CMF 對照（排序用、非臺南校正）：
# - moto 0.75：保守值；臺灣機車待轉／分流指向線文獻多為衝突率降幅（約 58–77%），
#   非直接總事故 CMF，故不用極端值以免高估效益（JHU 綜整／運研所試辦）。
# - signal 0.78：對照 Clearinghouse 號誌化相關量級（依型態適用占比 p 套用）。
# - ped 0.63：行人設施／時相概念值；僅當 pct_pedestrian 有觀測時才會被選到。
CMF = {
    "ped": {"cmf": 0.63, "cost": 20, "cost_level": "低", "label": "行人停讓線／行人時相", "col": "pct_pedestrian"},
    "signal": {"cmf": 0.78, "cost": 300, "cost_level": "高", "label": "新設號誌（紅綠燈）／停讓", "col": "pct_intersection"},
    "light": {"cmf": 0.72, "cost": 80, "cost_level": "中", "label": "夜間照明補強", "col": "pct_night"},
    "speed": {"cmf": 0.85, "cost": 20, "cost_level": "低", "label": "速限檢討＋減速標線／設施", "col": "pct_car"},
    "sight": {"cmf": 0.80, "cost": 20, "cost_level": "低", "label": "路口視距淨空", "col": "pct_poor_sight"},
    "moto": {"cmf": 0.75, "cost": 80, "cost_level": "中", "label": "機車待轉區／左轉動線", "col": "pct_motorcycle"},
}

# 型態優先序：無號誌→號誌；行人→時相；機車→待轉（避免幾乎只剩「減速」）
PRIORITY = {"signal": 100, "ped": 90, "moto": 80, "sight": 50, "light": 40, "speed": 20}


def place_for_plan(row: pd.Series) -> str:
    name = str(row.get("name") or "").strip()
    ut = str(row.get("unit_type") or "")
    is_ix = ut == "intersection" or int(row.get("is_intersection_unit", 0) or 0) == 1
    if name and name not in {"", "nan"} and not name.startswith("路口_"):
        return name
    return "該交叉路口" if is_ix else "該路段"


def build_action_plan(row: pd.Series, key: str, p: float) -> str:
    """產出含路名的具體改善計畫（給評審／現場看，不是空泛工法名）。"""
    place = place_for_plan(row)
    ut = str(row.get("unit_type") or "")
    is_ix = ut == "intersection" or int(row.get("is_intersection_unit", 0) or 0) == 1
    loc = f"「{place}」交叉口" if is_ix else f"「{place}」路段"
    pct = f"{min(max(p, 0.0), 1.0):.0%}"
    has_ped_phase = int(row.get("ped_phase", 0) or 0) == 1
    spd = float(row.get("speed_median") or 0)

    if key == "signal":
        return (
            f"計畫：在{loc}評估新設號誌燈（紅綠燈）或升級停讓管制；"
            f"現況無號誌／路口相關約 {pct}。"
            "需現場確認幹支路、視距與既有燈號後定案。"
        )
    if key == "moto":
        return (
            f"計畫：在{loc}劃設機車待轉區，並檢討左轉專用／保護時相動線"
            f"（機車相關約 {pct}）；對齊運研所待轉／減少側撞作法。"
        )
    if key == "ped":
        if has_ped_phase:
            return (
                f"計畫：在{loc}優化既有行人時相（早開／專用秒數），"
                f"並補強行人停讓線與斑馬線可見度（行人相關約 {pct}）。"
            )
        return (
            f"計畫：在{loc}增設行人停讓線／檢討行人專用或早開時相"
            f"（行人相關約 {pct}）；近學區者優先。"
        )
    if key == "speed":
        target = "40–50" if spd >= 50 else "速限標示"
        return (
            f"計畫：在{loc}辦理速限檢討（建議朝 {target} km/h 評估），"
            f"並增設減速標線／減速丘或警示（汽車相關約 {pct}）；非僅口頭宣導。"
        )
    if key == "sight":
        return (
            f"計畫：在{loc}清除視距三角的違停、植栽與招牌遮擋"
            f"（視距不良約 {pct}），必要時調整停車格。"
        )
    if key == "light":
        return (
            f"計畫：在{loc}補強路燈／路口照明與反光設施"
            f"（夜間事故約 {pct}），優先暗段與斑馬線區。"
        )
    return f"計畫：在{loc}辦理交通工程改善（需現場勘查）。"


def pick_treatment(row: pd.Series) -> dict:
    y = int(row["y_train"])
    if y < 5 or int(row.get("sample_insufficient", 0)) == 1:
        return {
            "treatment": "樣本不足／不建議工項",
            "treatment_short": "樣本不足／不建議工項",
            "action_plan": "件數偏少，建議先現場勘查，暫不提出具體施工項目。",
            "cmf": None,
            "cost": 0,
            "cost_level": "—",
            "p": 0.0,
            "delta": 0.0,
            "delta_severity": 0.0,
            "mu_after": float(row["eb"]),
            "reason": "件數<5",
            "recommend": False,
            "needs_field_survey": True,
            "benefit_per_cost": 0.0,
        }

    candidates = []
    p_ped = float(row["pct_pedestrian"])
    p_ns = float(row["pct_no_signal"])
    p_ix = float(row["pct_intersection"])
    # 無號誌＋路口型態 → 紅綠燈／停讓（門檻略放寬，避免幾乎選不到）
    if p_ns > 0.4 and (p_ix > 0.25 or str(row.get("unit_type")) == "intersection"):
        candidates.append(("signal", max(p_ns, p_ix)))
    if p_ped > 0.25:
        candidates.append(("ped", p_ped))
    if float(row["pct_night"]) > 0.25:
        candidates.append(("light", float(row["pct_night"])))
    if float(row["speed_median"]) >= 50 and float(row.get("pct_car", 0)) > 0.25:
        candidates.append(("speed", float(row["pct_car"])))
    if float(row["pct_poor_sight"]) > 0.15:
        candidates.append(("sight", float(row["pct_poor_sight"])))
    if float(row["pct_motorcycle"]) > 0.25:
        candidates.append(("moto", float(row["pct_motorcycle"])))

    if not candidates:
        place = place_for_plan(row)
        return {
            "treatment": "不建議此工項（條件不符）",
            "treatment_short": "不建議此工項（條件不符）",
            "action_plan": (
                f"「{place}」風險雖偏高，但行人／無號誌／機車等型態條件不符既有工法套件，"
                "建議現場勘查後再定具體工程。"
            ),
            "cmf": None,
            "cost": 0,
            "cost_level": "—",
            "p": 0.0,
            "delta": 0.0,
            "delta_severity": 0.0,
            "mu_after": float(row["eb"]),
            "reason": "無符合超額條件（例如高風險但行人／無號誌占比低）",
            "recommend": False,
            "needs_field_survey": True,
            "benefit_per_cost": 0.0,
            "non_recommend_example": True,
        }

    scored = []
    for key, p in candidates:
        meta = CMF[key]
        p = min(max(float(p), 0.0), 1.0)
        mu = float(row["eb"])
        mu2 = mu * (1 - p + p * meta["cmf"])
        delta = mu - mu2
        ytr = max(float(row["y_train"]), 1)
        sev_per = float(row.get("severity_train", ytr)) / ytr
        delta_sev = delta * sev_per
        bpc = delta / meta["cost"]
        # 型態優先 + 效益／成本：避免便宜「減速」幾乎通吃
        rank = PRIORITY.get(key, 0) * 10 + bpc * 1000 + delta
        scored.append(
            {
                "key": key,
                "rank": rank,
                "treatment_short": meta["label"],
                "action_plan": build_action_plan(row, key, p),
                "cmf": meta["cmf"],
                "cost": meta["cost"],
                "cost_level": meta["cost_level"],
                "p": p,
                "delta": delta,
                "delta_severity": delta_sev,
                "mu_after": mu2,
                "reason": key,
                "recommend": True,
                "needs_field_survey": True,
                "benefit_per_cost": bpc,
            }
        )
    scored.sort(key=lambda x: -x["rank"])
    best = scored[0]
    # treatment 欄改放「短標＋具體地點計畫」，UI 直接可讀
    best["treatment"] = f"{best['treatment_short']}｜{best['action_plan']}"
    # 次要配套（若有）寫進計畫尾端
    if len(scored) > 1:
        alt = scored[1]
        best["action_plan"] = (
            best["action_plan"]
            + f" 配套可再評估：{alt['treatment_short']}。"
        )
        best["treatment"] = f"{best['treatment_short']}｜{best['action_plan']}"
    return best


def city_excess_reasons(row: pd.Series, city: dict) -> list[dict]:
    if int(row.get("sample_insufficient", 0)) == 1 or int(row["y_train"]) < 5:
        return []  # 樣本不足不顯示原因
    reasons = []
    mapping = [
        ("夜間偏高", "pct_night"),
        ("行人相關偏高", "pct_pedestrian"),
        ("機車相關偏高", "pct_motorcycle"),
        ("路口／無號誌", "pct_no_signal"),
        ("視距不良偏高", "pct_poor_sight"),
    ]
    for label, col in mapping:
        p = float(row[col])
        base = float(city[col])
        excess = p - base
        if excess > 0.15:
            reasons.append({"label": label, "pct": round(p * 100, 1), "excess_pp": round(excess * 100, 1)})
    return sorted(reasons, key=lambda x: -x["excess_pp"])[:2]
