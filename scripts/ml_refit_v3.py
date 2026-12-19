# -*- coding: utf-8 -*-
"""用 v3 选中超参数与 holdout best_iter，在全部已标注数据（截至 2026-11-20）上重拟合，生成最新分数。

注意：评估指标（walk_forward / test_metrics）仍保留自 holdout 报告，不因重拟合改变。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import lightgbm as lgb  # noqa: E402
from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, now_str  # noqa: E402
import ml_train_v3 as M  # noqa: E402


def main():
    model_dir = Path(get_data_dir()) / "models"
    meta_path = model_dir / "lgbm_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    params = {"objective": "regression", "metric": "rmse", "boosting_type": "gbdt", "bagging_freq": 1,
              "n_jobs": -1, "verbosity": -1, "random_state": 42, "max_bin": 127, **meta["selected_params"]}
    panel, last_date, latest, features, coverage = M.build_panel_v3()
    assert features == meta["features"], "feature list mismatch"
    rounds = 161
    print(f"REFIT rows={len(panel)} features={len(features)} rounds={rounds} latest={len(latest)}", flush=True)
    dtr = lgb.Dataset(panel[features], label=panel["target"])
    model = lgb.train(params, dtr, num_boost_round=rounds)
    latest = latest.copy()
    latest["score"] = model.predict(latest[features])
    latest["rank"] = latest["score"].rank(ascending=False, method="min").astype(int)
    latest["percentile"] = latest["score"].rank(pct=True, method="average") * 100.0
    universe = int(len(latest))
    model_version = meta["model_version"]
    with db_conn() as conn:
        conn.execute("DELETE FROM ml_score")
        conn.executemany(
            "INSERT OR REPLACE INTO ml_score(code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            [(str(r["code"]), last_date, model_version, float(r["score"]), float(r["score"]), int(r["rank"]), universe,
              float(r["percentile"]), now_str()) for r in latest.to_dict("records")])
    (model_dir / "lgbm_rank_v3.txt").write_text(model.model_to_string(), encoding="utf-8")
    gain = model.feature_importance(importance_type="gain")
    fi = sorted(zip(features, [float(x) for x in gain]), key=lambda x: -x[1])[:15]
    meta["feature_importance_gain_top12"] = [{"feature": k, "gain": round(v, 2)} for k, v in fi]
    meta["latest_scores"] = {"trade_date": str(last_date), "universe": universe, "stored": int(len(latest))}
    meta["production_refit"] = {"trained_at": now_str(), "rows": int(len(panel)), "rounds": rounds,
                                "label_end": str(panel["trade_date"].max()),
                                "note": "最新打分的生产模型用全部已标注数据重拟合（rounds=holdout best_iter）；评估指标仍为 holdout 报告，不因此改变。"}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (model_dir / "lgbm_meta_v3.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("REFIT DONE", json.dumps({"latest": meta["latest_scores"], "top": fi[:6]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
