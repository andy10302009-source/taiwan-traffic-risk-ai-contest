"""以 114 年驗證選定的新模型（EB glm 路網＋鄰近、每處排序）。方案已先用 113 年選定，這裡不再挑選。

輸出 risk/new_model_114.json；不改動任何既有成果。
用法：.venv\\Scripts\\python.exe scripts\\verify_new_model.py --counts-cache A --unit-cache C
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest_cities as bt  # noqa: E402
import model_select as ms  # noqa: E402


def predict(f, years: list[str]) -> np.ndarray:
    tot = sum(f[f"y_{y}"].to_numpy(float) for y in years)
    g, nbc = ms.add_neighbors(f, tot)
    return ms.eb(tot, ms.oof_mu(g, ms.NET + nbc, tot, "glm"), f.district.to_numpy()) / len(years)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--counts-cache", required=True)
    ap.add_argument("--unit-cache", required=True)
    a = ap.parse_args()
    f = ms.load_all(a.counts_cache, a.unit_cache)
    L, y = f.length_m.to_numpy(), f.y_114.to_numpy(float)
    four, two = ["110", "111", "112", "113"], ["112", "113"]
    h = lambda ys: sum(f[f"y_{v}"].to_numpy(float) for v in ys) / len(ys)  # noqa: E731
    new = predict(f, four)
    S = {"新模型": new, "新模型(只用112-113)": predict(f, two), "四年歷史｜每處": h(four), "兩年歷史｜每處": h(two),
         "兩年歷史｜每公尺": h(two) / L, "113熱點｜每處": h(["113"]), "113熱點｜每公尺": h(["113"]) / L}
    names = [c + d for c, d in bt.PLACES]
    idx = [np.flatnonzero((f.district == n).to_numpy()) for n in names]
    res, hits = {}, {}
    for q in bt.PCTS:
        k = f"{int(q * 100)}"
        hits[k] = {n: [bt.top_weight(s[ix], q) for ix in idx] for n, s in S.items()}
        res[k] = {n: {"cap": [float((w * y[ix]).sum() / y[ix].sum()) for w, ix in zip(ws, idx)],
                      "len": [float((w * L[ix]).sum() / L[ix].sum()) for w, ix in zip(ws, idx)]} for n, ws in hits[k].items()}
    old = {r["city"] + r["district"]: r["capture"] for r in json.loads((bt.ROOT / "risk/backtest_cities.json").read_text(encoding="utf-8"))["cities"]}
    for k in res:
        res[k]["現行模型"] = {"cap": [old[n][k]["model"] for n in names]}
    rng = np.random.default_rng(bt.SEED)
    out = {"cities": names, "capture": res, "summary": {}}
    for label, use in (("21區", np.arange(1, 22)), ("20區(再排除嘉義市西區)", np.array([i for i in range(1, 22) if names[i] != "嘉義市西區"]))):
        B = rng.integers(0, len(use), (10000, len(use)))
        for k, r in res.items():
            new_c = np.array(r["新模型"]["cap"])[use]
            d = {"新模型": float(new_c.mean())}
            for n in r:
                if n == "新模型":
                    continue
                c = np.array(r[n]["cap"])[use]
                diff = new_c - c
                d[n] = {"mean": float(c.mean()), "差": float(diff.mean()), "ci95": [float(v) for v in np.percentile(diff[B].mean(1), [2.5, 97.5])],
                        "勝": int((diff > 1e-9).sum()), "負": int((diff < -1e-9).sum())}
            out["summary"][f"{label}@{k}"] = d
    ix = idx[0]
    B = rng.multinomial(len(ix), np.full(len(ix), 1 / len(ix)), size=bt.N_BOOT)
    den = B @ y[ix]
    bs = {n: (B @ (hits["10"][n][0] * y[ix])) / den for n in S}
    out["永康@10"] = {n: {"cap": res["10"][n]["cap"][0], "ci95": [float(v) for v in np.percentile(bs[n], [2.5, 97.5])],
                        "新模型-此法 ci95": [float(v) for v in np.percentile(bs["新模型"] - bs[n], [2.5, 97.5])]} for n in S}
    out["永康@10"]["現行模型"] = {"cap": res["10"]["現行模型"]["cap"][0]}
    out["路長占比@10(21區)"] = {n: float(np.mean(v["len"][1:])) for n, v in res["10"].items() if "len" in v}
    out["MAE"] = {n: float(np.abs(S[n] - y).mean()) for n in ("新模型", "四年歷史｜每處", "兩年歷史｜每處", "113熱點｜每處")}
    (bt.ROOT / "risk/new_model_114.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for k in ("summary", "永康@10", "路長占比@10(21區)", "MAE"):
        print(k, json.dumps(out[k], ensure_ascii=False, indent=0).replace("\n", " ").replace("}, ", "},\n"))


if __name__ == "__main__":
    main()
