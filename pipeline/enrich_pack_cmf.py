"""為既有 city_run 專案 pack 補齊 cost／CMF／p／delta（①預算／②車流必要）。"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web import projects as user_projects  # noqa: E402

CMF = {
    "ped": {"cmf": 0.63, "cost": 20, "cost_level": "低", "label": "行人停讓線／行人時相", "col": "pct_pedestrian"},
    "signal": {"cmf": 0.78, "cost": 300, "cost_level": "高", "label": "新設號誌（紅綠燈）／停讓", "col": "pct_intersection"},
    "light": {"cmf": 0.72, "cost": 80, "cost_level": "中", "label": "夜間照明補強", "col": "pct_night"},
    "speed": {"cmf": 0.85, "cost": 20, "cost_level": "低", "label": "速限檢討＋減速標線／設施", "col": "pct_car"},
    "sight": {"cmf": 0.80, "cost": 20, "cost_level": "低", "label": "路口視距淨空", "col": "pct_poor_sight"},
    "moto": {"cmf": 0.75, "cost": 80, "cost_level": "中", "label": "機車待轉區／左轉動線", "col": "pct_motorcycle"},
}
PRIORITY = {"signal": 6, "ped": 5, "moto": 4, "light": 3, "sight": 2, "speed": 1}


def _pick(row) -> dict:
    y = int(row.get("y_train") or 0)
    place = str(row.get("name") or row.get("segment_id") or "")
    eb = float(row.get("eb") or 0)
    if y < 3 or int(row.get("sample_insufficient") or 0) == 1:
        return {
            "treatment": "樣本不足／先勘查",
            "treatment_short": "樣本不足／先勘查",
            "action_plan": f"「{place}」訓練期件數偏少，建議先現場勘查。",
            "cmf": None,
            "cost": 0,
            "cost_level": "—",
            "p": 0.0,
            "delta": 0.0,
            "delta_severity": 0.0,
            "mu_after": eb,
            "recommend": False,
        }
    cands = []
    p_ns = float(row.get("pct_no_signal") or 0)
    p_ix = float(row.get("pct_intersection") or 0)
    if p_ns > 0.35 and (p_ix > 0.2 or str(row.get("unit_type")) == "intersection"):
        cands.append(("signal", max(p_ns, p_ix)))
    for key, meta in CMF.items():
        if key == "signal":
            continue
        pv = float(row.get(meta["col"]) or 0)
        thr = 0.2 if key != "sight" else 0.12
        if key == "speed" and float(row.get("speed_median") or 0) < 50:
            continue
        if pv > thr:
            cands.append((key, pv))
    if not cands:
        return {
            "treatment": "條件不符既有工法｜先勘查",
            "treatment_short": "先勘查",
            "action_plan": f"「{place}」風險偏高但型態不符既有工法套件，建議現場勘查。",
            "cmf": None,
            "cost": 0,
            "cost_level": "—",
            "p": 0.0,
            "delta": 0.0,
            "delta_severity": 0.0,
            "mu_after": eb,
            "recommend": False,
        }
    scored = []
    for key, p in cands:
        meta = CMF[key]
        p = min(max(float(p), 0.0), 1.0)
        mu2 = eb * (1 - p + p * meta["cmf"])
        delta = eb - mu2
        ytr = max(float(y), 1)
        sev_per = float(row.get("severity_train", ytr)) / ytr
        bpc = delta / meta["cost"]
        scored.append(
            {
                "treatment": f"{meta['label']}｜於「{place}」優先檢討。",
                "treatment_short": meta["label"],
                "action_plan": f"於「{place}」採「{meta['label']}」（型態占比約 {p:.0%}）。",
                "cmf": meta["cmf"],
                "cost": meta["cost"],
                "cost_level": meta["cost_level"],
                "p": p,
                "delta": delta,
                "delta_severity": delta * sev_per,
                "mu_after": mu2,
                "recommend": True,
                "rank": PRIORITY.get(key, 0) * 10 + bpc * 1000 + delta,
            }
        )
    scored.sort(key=lambda x: -x["rank"])
    best = scored[0]
    best.pop("rank", None)
    return best


def _crash_form_clause(row) -> str:
    ss = float(row.get("pct_sideswipe") or 0)
    re_ = float(row.get("pct_rear_end") or 0)
    ang = float(row.get("pct_angle") or 0)
    oth = float(row.get("pct_other_crash") or 0)
    parts = [(n, p) for n, p in (("擦撞", ss), ("追撞", re_), ("交叉／側撞", ang), ("其他", oth)) if p >= 0.05]
    if not parts:
        return ""
    top_n, _ = max(parts, key=lambda x: x[1])
    detail = "、".join(f"{n}約 {int(round(p * 100))}%" for n, p in sorted(parts, key=lambda x: -x[1])[:3])
    return f"{top_n}較多（{detail}）"


def _reasons(row) -> list:
    items = []
    mapping = [
        ("機車相關", "pct_motorcycle"),
        ("行人相關", "pct_pedestrian"),
        ("夜間", "pct_night"),
        ("無號誌", "pct_no_signal"),
        ("路口衝突", "pct_intersection"),
        ("視距", "pct_poor_sight"),
    ]
    form = _crash_form_clause(row)
    attached = False
    for lab, col in mapping:
        pct = int(100 * float(row.get(col) or 0))
        if pct >= 15:
            item = {"label": lab, "pct": pct}
            if form and not attached and lab in {"機車相關", "路口衝突"}:
                item["form"] = form
                attached = True
            items.append(item)
    return items[:5] or [{"label": "綜合風險", "pct": 50}]


def enrich_project(project_id: str) -> dict:
    base = user_projects._proj_dir(project_id)
    risk = base / "pack" / "risk"
    feat = base / "pack" / "features"
    cards_path = risk / "segment_cards.json"
    feat_path = feat / "segment_features.parquet"
    if not cards_path.exists():
        raise FileNotFoundError(cards_path)
    cards = pd.read_json(cards_path)
    if feat_path.exists():
        full = pd.read_parquet(feat_path)
        keep = [c for c in full.columns if c == "segment_id" or c.startswith("pct_") or c in {
            "y_train", "y_112", "y_113", "y_114", "severity_train", "speed_median", "unit_type", "length_m"
        }]
        cards = cards.merge(full[keep], on="segment_id", how="left", suffixes=("", "_f"))
        for c in list(cards.columns):
            if c.endswith("_f") and c[:-2] not in cards.columns:
                cards[c[:-2]] = cards[c]
        # prefer left for duplicate year cols
        drop_f = [c for c in cards.columns if c.endswith("_f")]
        cards = cards.drop(columns=drop_f, errors="ignore")

    treats = cards.apply(_pick, axis=1)
    for col in ("treatment", "treatment_short", "action_plan", "cmf", "cost", "cost_level", "p", "delta", "delta_severity", "mu_after", "recommend"):
        cards[col] = treats.map(lambda d, c=col: d.get(c))
    cards["reasons"] = cards.apply(_reasons, axis=1)

    def _reasons_text(xs):
        bits = []
        for x in xs or []:
            if not isinstance(x, dict):
                bits.append(str(x))
                continue
            base = f"{x.get('label', '')}（約 {x.get('pct', '')}%"
            if x.get("form"):
                base += f"，{x['form']}"
            base += "）"
            bits.append(base)
        return "；".join(bits)

    cards["reasons_text"] = cards["reasons"].map(_reasons_text)
    cards["improve"] = cards.apply(
        lambda r: {
            "short": r["treatment_short"],
            "plan": r["action_plan"],
            "cmf": r["cmf"],
            "cost": int(r["cost"] or 0),
            "cost_level": r["cost_level"],
            "delta": float(r["delta"] or 0),
        },
        axis=1,
    )

    out_cols = [
        "segment_id", "name", "unit_type", "eb", "mu_nb", "r", "psi",
        "y_train", "y_112", "y_113", "y_114", "sample_insufficient",
        "in_model_top10", "in_hot_top10", "recommend", "pct_above_city",
        "reasons", "reasons_text", "treatment", "treatment_short", "action_plan",
        "cmf", "p", "cost", "cost_level", "delta", "delta_severity", "mu_after",
        "length_m", "improve", "road_class",
    ]
    for c in out_cols:
        if c not in cards.columns:
            if c == "length_m":
                cards[c] = 50.0
            elif c == "pct_above_city":
                cards[c] = 0.0
            elif c == "road_class":
                cards[c] = "一般市區"
            elif c in ("sample_insufficient", "in_model_top10", "in_hot_top10"):
                cards[c] = False
    cards[out_cols].to_json(cards_path, orient="records", force_ascii=False)

    # capture phi_train_only
    cap_path = risk / "capture.json"
    if cap_path.exists():
        cap = json.loads(cap_path.read_text(encoding="utf-8"))
        if "phi_train_only" not in cap and "phi" in cap:
            cap["phi_train_only"] = cap["phi"]
        cap_path.write_text(json.dumps(cap, ensure_ascii=False, indent=2), encoding="utf-8")

    # budget list
    pool = cards[(cards["recommend"] == True) & (cards["cost"].fillna(0).astype(float) > 0)].copy()
    if not pool.empty:
        pool = pool.assign(bpc=pool["delta"] / pool["cost"].clip(lower=1)).nlargest(40, "bpc")
        budgets = {
            "1000": {
                "segment_ids": list(pool["segment_id"].head(20)),
                "items": [
                    {
                        "segment_id": str(r.segment_id),
                        "name": str(r.name),
                        "cost": int(r.cost),
                        "delta": float(r.delta),
                        "treatment_short": str(r.treatment_short),
                    }
                    for r in pool.head(20).itertuples()
                ],
            }
        }
        (risk / "budget_lists.json").write_text(json.dumps(budgets, ensure_ascii=False, indent=2), encoding="utf-8")

    # missed enrich if thin
    missed_path = risk / "missed_case.json"
    if missed_path.exists():
        missed = json.loads(missed_path.read_text(encoding="utf-8"))
        if not missed.get("cases"):
            ranks = cards.copy()
            ranks["rank_model"] = ranks["r"].rank(ascending=False, method="min").astype(int)
            if "y_113" in ranks.columns:
                ranks["rank_hot"] = ranks["y_113"].rank(ascending=False, method="min").astype(int)
            else:
                ranks["rank_hot"] = 0
            pool_m = ranks
            if "in_model_top10" in ranks.columns and "y_114" in ranks.columns:
                cand = ranks[(~ranks["in_model_top10"].astype(bool)) & (ranks["y_114"] > 0)]
                if not cand.empty:
                    pool_m = cand.nlargest(5, "y_114")
            cases = []
            for _, c in pool_m.head(5).iterrows():
                cases.append(
                    {
                        "segment_id": str(c["segment_id"]),
                        "name": str(c.get("name") or ""),
                        "y_112": int(c.get("y_112") or 0),
                        "y_113": int(c.get("y_113") or 0),
                        "y_114": int(c.get("y_114") or 0),
                        "eb": float(c.get("eb") or 0),
                        "pct_motorcycle": float(c.get("pct_motorcycle") or 0),
                        "pct_no_signal": float(c.get("pct_no_signal") or 0),
                        "rank_model": int(c.get("rank_model") or 0),
                        "rank_hot": int(c.get("rank_hot") or 0),
                    }
                )
            missed["cases"] = cases
            if cases and not missed.get("story"):
                top = cases[0]
                missed["story"] = (
                    f"「{top['name']}」為漏網示意：模型前 10% 未涵蓋，但對照年仍有事故。"
                    f" 114 約 {top['y_114']} 件。"
                )
            missed_path.write_text(json.dumps(missed, ensure_ascii=False, indent=2), encoding="utf-8")

    n_rec = int(cards["recommend"].fillna(False).astype(bool).sum())
    n_cost = int((cards["cost"].fillna(0).astype(float) > 0).sum())
    return {"ok": True, "project_id": project_id, "n": len(cards), "n_recommend": n_rec, "n_with_cost": n_cost}


def main():
    pid = sys.argv[1] if len(sys.argv) > 1 else None
    if not pid:
        act = ROOT / "user_projects" / "active.json"
        if act.exists():
            pid = json.loads(act.read_text(encoding="utf-8")).get("project_id")
    if not pid:
        raise SystemExit("usage: enrich_pack_cmf.py <project_id>")
    print(json.dumps(enrich_project(pid), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
