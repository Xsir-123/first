# -*- coding: utf-8 -*-
"""LightGBM 横截面多因子选股（纯量价+市场环境因子）。

数据源：腾讯前复权日线（web.ifzq.gtimg.cn，640 根日 K，约 2.6 年）+ baostock 的 HS300 成分名单。
流程：并发拉取 HS300 抽样 + 自选真实股 → 因子 → 时序切分训练/验证/测试 → RankIC/分组/调仓回测 → 保存模型 → 最新分位入库。

产物（本地 data/，不进 Git）：
    data/models/lgbm_rank_v1.txt   模型
    data/models/lgbm_meta.json     指标/特征/切分/回测摘要
    SQLite ml_daily / ml_score     训练面板 + 最新打分

用法：
    python scripts/ml_train.py --fetch-only --universe 150
    python scripts/ml_train.py --train-only
    python scripts/ml_train.py --universe 150            # 拉数 + 训练（默认先清空重建面板）
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import random
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, init_db, now_str  # noqa: E402

FEATURES = [
    "ret5", "ret10", "ret20", "ret60", "vol20", "vol60",
    "bias5", "bias10", "bias20", "bias60", "rsi14",
    "amp20", "up_ratio20", "log_vol20", "vol_ratio",
    "mkt_ret20", "mkt_ret60", "mkt_ma20_gap", "mkt_ma60_gap",
]
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


def _num(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


def _sym6(code: str) -> str:
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def _fetch_kline(sym: str, count: int = 640, retries: int = 2) -> list[tuple]:
    last = None
    for _ in range(retries + 1):
        try:
            r = httpx.get(KLINE_URL, params={"param": f"{sym},day,,,{count},qfq"},
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36",
                                   "Referer": "https://gu.qq.com/"}, timeout=25.0)
            r.raise_for_status()
            j = r.json()
            data = (j.get("data") or {}).get(sym) or {}
            kl = data.get("qfqday") or data.get("day") or []
            rows = []
            for it in kl:
                if not isinstance(it, list) or len(it) < 6:
                    continue
                d = str(it[0])[:10]
                o, c, h, l, v = _num(it[1]), _num(it[2]), _num(it[3]), _num(it[4]), _num(it[5])
                if not d or c is None or c <= 0:
                    continue
                rows.append((d, o, c, h, l, v))
            if rows:
                return rows
            last = RuntimeError("empty qfqday")
        except Exception as exc:
            last = exc
            time.sleep(0.8)
    raise RuntimeError(str(last)[:100])


def fetch_panel(universe_size: int, years: int = 4, force: bool = False) -> None:
    import baostock as bs

    init_db()
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
    try:
        rs = bs.query_hs300_stocks()
        rows = []
        while rs.error_code == "0" and rs.next():
            rows.append(rs.get_row_data())
    finally:
        bs.logout()
    names = {}
    for r in rows:
        if len(r) >= 2:
            c = r[1].split(".")[-1]
            names[c] = r[2] if len(r) > 2 else ""
    codes = sorted(names.keys())
    random.Random(42).shuffle(codes)
    codes = codes[:universe_size]
    with db_conn() as conn:
        w = [r["code"] for r in conn.execute(
            "SELECT w.code FROM watchlist w LEFT JOIN stock_basic b ON b.code=w.code "
            "WHERE COALESCE(b.name,'') NOT LIKE '演示%'").fetchall()]
    for c in w:
        if c not in codes:
            codes.append(c)

    t0 = time.time()
    if force:
        with db_conn() as conn:
            conn.execute("DELETE FROM ml_daily")
            conn.execute("DELETE FROM ml_score")

    # 先基准（沪深300）
    idx_rows = _fetch_kline("sh000300")
    def _to_db(code, raw, is_index=False):
        batch = []
        prev = None
        for d, o, c, h, l, v in raw:
            pre = prev
            pct = ((c / prev - 1) * 100) if (prev and not is_index) else ((c / prev - 1) * 100 if prev else None)
            batch.append((code, d, o, h, l, c, pre, v, None, None, pct, None, None, None, None, 0, 1))
            prev = c
        return batch

    index_batch = _to_db("000300", idx_rows)
    with db_conn() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO ml_daily(code,trade_date,open,high,low,close,preclose,volume,amount,turn,pct_chg,"
            "pe_ttm,pb_mrq,ps_ttm,pcf_ttm,is_st,tradestatus) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", index_batch)
    print(f"[fetch] index 000300 rows={len(index_batch)} last={index_batch[-1][1] if index_batch else None}", flush=True)

    def work(code):
        try:
            raw = _fetch_kline(_sym6(code))
            return code, _to_db(code, raw), None
        except Exception as exc:
            return code, [], str(exc)[:100]

    fetched = 0
    failed = []
    done = 0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        for code, batch, err in ex.map(work, codes):
            done += 1
            if batch:
                with db_conn() as conn:
                    conn.executemany(
                        "INSERT OR REPLACE INTO ml_daily(code,trade_date,open,high,low,close,preclose,volume,amount,turn,pct_chg,"
                        "pe_ttm,pb_mrq,ps_ttm,pcf_ttm,is_st,tradestatus) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                fetched += 1
            else:
                failed.append((code, err))
            if done % 20 == 0:
                print(f"[fetch] {done}/{len(codes)} fetched={fetched} failed={len(failed)} elapsed={time.time()-t0:.0f}s", flush=True)
    print("FETCH_DONE", json.dumps({"codes": len(codes), "fetched": fetched, "failed": len(failed),
                                     "bar_range": [idx_rows[0][0] if idx_rows else None, idx_rows[-1][0] if idx_rows else None],
                                     "elapsed_s": round(time.time() - t0, 1)}, ensure_ascii=False), flush=True)
    if failed:
        print("FAILED_SAMPLE", failed[:8], flush=True)


def build_panel() -> tuple[pd.DataFrame, str]:
    with db_conn() as conn:
        df = pd.read_sql_query("SELECT * FROM ml_daily", conn)
    if df.empty:
        raise RuntimeError("ml_daily 为空，请先拉数")
    bench = df[df["code"] == "000300"].sort_values("trade_date").copy()
    if bench.empty:
        raise RuntimeError("缺少 000300 基准数据")
    bclose = bench["close"].astype(float)
    bench["mkt_ret20"] = bclose.pct_change(20)
    bench["mkt_ret60"] = bclose.pct_change(60)
    bench["mkt_ma20_gap"] = bclose / bclose.rolling(20).mean() - 1
    bench["mkt_ma60_gap"] = bclose / bclose.rolling(60).mean() - 1
    bcols = ["trade_date", "mkt_ret20", "mkt_ret60", "mkt_ma20_gap", "mkt_ma60_gap"]

    stocks = df[df["code"] != "000300"].copy()
    parts = []
    for _, g in stocks.groupby("code", sort=False):
        g = g.sort_values("trade_date").copy()
        c = g["close"].astype(float)
        ret1 = c.pct_change()
        g["ret5"] = c.pct_change(5)
        g["ret10"] = c.pct_change(10)
        g["ret20"] = c.pct_change(20)
        g["ret60"] = c.pct_change(60)
        g["vol20"] = ret1.rolling(20).std() * np.sqrt(252)
        g["vol60"] = ret1.rolling(60).std() * np.sqrt(252)
        for w in (5, 10, 20, 60):
            g[f"bias{w}"] = c / c.rolling(w).mean() - 1
        delta = c.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta).clip(lower=0).rolling(14).mean()
        rs_ = gain / loss.replace(0, np.nan)
        g["rsi14"] = (100 - 100 / (1 + rs_)).fillna(100.0)
        g["amp"] = (g["high"] - g["low"]) / g["preclose"].replace(0, np.nan)
        g["amp20"] = g["amp"].rolling(20).mean()
        g["up_ratio20"] = (g["pct_chg"] > 0).rolling(20).mean()
        vol = g["volume"].astype(float)
        g["log_vol20"] = np.log1p(vol.rolling(20).mean())
        g["vol_ratio"] = vol.rolling(5).mean() / vol.rolling(20).mean().replace(0, np.nan)
        g["fwd20"] = c.shift(-20) / c - 1
        parts.append(g)
    panel = pd.concat(parts, ignore_index=True)
    panel = panel.merge(bench[bcols], on="trade_date", how="left")
    panel = panel[(panel["close"] > 0) & (panel["volume"] > 0)]
    # 过滤极端流动性/价格异常（停牌表现为 volume=0 已被剔除）
    panel["target"] = np.nan
    panel["y_excess"] = np.nan
    for _, idx in panel.groupby("trade_date").groups.items():
        sub = panel.loc[idx]
        valid = sub["fwd20"].notna()
        if valid.sum() < 20:
            continue
        mean = sub.loc[valid, "fwd20"].mean()
        ex = sub.loc[valid, "fwd20"] - mean
        lo, hi = ex.quantile(0.01), ex.quantile(0.99)
        panel.loc[ex.index, "y_excess"] = ex
        panel.loc[ex.index, "target"] = ex.clip(lo, hi)
    panel = panel.replace([np.inf, -np.inf], np.nan)
    last_date = str(bench["trade_date"].max())
    # 最新交易日的特征行（没有未来标签也可以打分）用于最新预测
    latest_frame = panel[(panel["trade_date"] == last_date) & panel[FEATURES].notna().all(axis=1)].copy()
    latest_frame = latest_frame.sort_values("code").reset_index(drop=True)
    need = FEATURES + ["target", "fwd20", "trade_date", "code"]
    labeled = panel.dropna(subset=need).sort_values(["trade_date", "code"]).reset_index(drop=True)
    return labeled, last_date, latest_frame


def evaluate(model, test: pd.DataFrame, best_iter: int) -> dict:
    t = test.copy()
    t["pred"] = model.predict(t[FEATURES], num_iteration=best_iter)
    ic, spreads, top_ex, hit = [], [], [], []
    for _, g in t.groupby("trade_date"):
        if len(g) < 10:
            continue
        icv = g["pred"].corr(g["fwd20"], method="spearman")
        if pd.notna(icv):
            ic.append(float(icv))
        qh, ql = g["pred"].quantile(0.8), g["pred"].quantile(0.2)
        top = g[g["pred"] >= qh]["fwd20"].mean()
        bot = g[g["pred"] <= ql]["fwd20"].mean()
        spreads.append(float(top - bot))
        top_ex.append(float(top - g["fwd20"].mean()))
        hit.append(float((np.sign(g["pred"] - g["pred"].mean()) == np.sign(g["fwd20"] - g["fwd20"].mean())).mean()))
    ic_s = pd.Series(ic, dtype=float)
    out = {
        "test_dates": int(t["trade_date"].nunique()), "test_samples": int(len(t)),
        "rank_ic_mean": float(ic_s.mean()) if len(ic_s) else None,
        "rank_ic_std": float(ic_s.std()) if len(ic_s) else None,
        "icir": float(ic_s.mean() / ic_s.std()) if len(ic_s) and ic_s.std() else None,
        "rank_ic_positive_ratio": float((ic_s > 0).mean()) if len(ic_s) else None,
        "top20pct_minus_bottom20pct_mean_20d": float(np.nanmean(spreads)) if spreads else None,
        "top20pct_excess_vs_universe_mean_20d": float(np.nanmean(top_ex)) if top_ex else None,
        "within_day_direction_accuracy": float(np.nanmean(hit)) if hit else None,
    }
    dates = sorted(t["trade_date"].unique())
    rebal = dates[::20]
    port, bench_rets = [], []
    for d in rebal:
        g = t[t["trade_date"] == d]
        if len(g) < 20:
            continue
        top = g.nlargest(20, "pred")["fwd20"].mean()
        port.append(float(top - 0.002))
        bench_rets.append(float(g["fwd20"].mean()))
    if port:
        p = np.array(port); b = np.array(bench_rets)
        out["backtest_20d_rebalance"] = {
            "periods": int(len(p)), "dates": [str(rebal[0]), str(rebal[-1])],
            "top20_mean_period_return": float(p.mean()), "universe_equalweight_mean_period_return": float(b.mean()),
            "mean_period_excess": float((p - b).mean()), "win_rate_vs_universe": float((p > b).mean()),
            "cumulative_top20_with_cost": float(np.prod(1 + p) - 1),
            "cumulative_universe": float(np.prod(1 + b) - 1),
        }
    return out


def train_and_score(args) -> None:
    import lightgbm as lgb

    panel, last_raw_date, latest_frame = build_panel()
    dates = sorted(panel["trade_date"].unique())
    if len(dates) < 150:
        raise RuntimeError(f"可用交易日太少（{len(dates)}），无法训练")
    n = len(dates)
    tr_end = dates[int(n * 0.64)]
    va_end = dates[int(n * 0.80)]
    train = panel[panel["trade_date"] <= tr_end]
    valid = panel[(panel["trade_date"] > tr_end) & (panel["trade_date"] <= va_end)]
    test = panel[panel["trade_date"] > va_end]
    print("PANEL", json.dumps({"samples": int(len(panel)), "codes": int(panel["code"].nunique()), "dates": n,
                                "train": [train["trade_date"].min(), train["trade_date"].max(), len(train)],
                                "valid": [valid["trade_date"].min(), valid["trade_date"].max(), len(valid)],
                                "test": [test["trade_date"].min(), test["trade_date"].max(), len(test)]}, ensure_ascii=False), flush=True)
    params = {
        "objective": "regression", "metric": "rmse", "learning_rate": 0.03,
        "num_leaves": 31, "max_depth": 6, "min_child_samples": 100,
        "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.8,
        "reg_alpha": 0.1, "reg_lambda": 1.0, "n_jobs": -1, "verbosity": -1,
        "random_state": 42, "deterministic": False,
    }
    dtrain = lgb.Dataset(train[FEATURES], label=train["target"], free_raw_data=False)
    dvalid = lgb.Dataset(valid[FEATURES], label=valid["target"], reference=dtrain)
    model = lgb.train(params, dtrain, num_boost_round=800, valid_sets=[dvalid],
                      callbacks=[lgb.early_stopping(60, verbose=False), lgb.log_evaluation(0)])
    best_iter = int(model.best_iteration or model.current_iteration())
    print("TRAINED best_iteration=", best_iter, flush=True)

    metrics = evaluate(model, test, best_iter)
    valid_metrics = evaluate(model, valid, best_iter)
    model_dir = Path(get_data_dir()) / "models"
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / "lgbm_rank_v1.txt"
    # 用 Python 写模型文本，绕开 LightGBM C++ 文件接口在中文路径/受限 ACL 下的写入失败
    model_path.write_text(model.model_to_string(), encoding="utf-8")

    model_version = "lgbm_rank_v1_" + dt.datetime.now().strftime("%Y%m%d%H%M")
    latest_date = last_raw_date
    latest = latest_frame.copy()
    if latest.empty:
        latest_date = str(panel["trade_date"].max())
        latest = panel[panel["trade_date"] == latest_date].copy()
    latest["score"] = model.predict(latest[FEATURES], num_iteration=best_iter)
    latest["rank"] = latest["score"].rank(ascending=False, method="min").astype(int)
    latest["percentile"] = latest["score"].rank(pct=True, method="average") * 100.0
    universe = int(len(latest))
    with db_conn() as conn:
        conn.execute("DELETE FROM ml_score WHERE model_version=?", (model_version,))
        conn.executemany(
            "INSERT OR REPLACE INTO ml_score(code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(str(r["code"]), latest_date, model_version, float(r["score"]), float(r["score"]), int(r["rank"]), universe,
              float(r["percentile"]), now_str()) for r in latest.to_dict("records")],
        )
    gain = model.feature_importance(importance_type="gain")
    fi = sorted(zip(FEATURES, [float(x) for x in gain]), key=lambda x: -x[1])[:12]
    meta = {
        "model_version": model_version, "trained_at": now_str(),
        "model_type": "LightGBM regression · 预测未来20个交易日横截面超额收益（纯量价+市场环境因子）",
        "target": "future_20d_return - cross_section_mean (winsorized 1%/99%)",
        "features": FEATURES, "feature_importance_gain_top12": [{"feature": k, "gain": round(v, 2)} for k, v in fi],
        "params": params, "best_iteration": best_iter,
        "data": {"panel_samples": int(len(panel)), "stocks": int(panel["code"].nunique()), "feature_dates": int(n),
                 "label_last_date": str(panel["trade_date"].max()), "data_end": str(last_raw_date),
                 "train": [str(train["trade_date"].min()), str(train["trade_date"].max()), int(len(train))],
                 "valid": [str(valid["trade_date"].min()), str(valid["trade_date"].max()), int(len(valid))],
                 "test": [str(test["trade_date"].min()), str(test["trade_date"].max()), int(len(test))]},
        "test_metrics": metrics, "valid_metrics": valid_metrics,
        "latest_scores": {"trade_date": str(latest_date), "universe": universe, "stored": int(len(latest))},
        "data_source": "腾讯前复权日K（640根≈2.6年）；HS300 抽样 + 自选真实股；仅量价/市场因子，无财务/估值因子",
        "note": "训练面板股票池为当前 HS300 抽样，存在幸存者偏差；回测为每20交易日调仓前20名、扣0.2%/期成本，未考虑涨跌停/停牌/容量；仅研究参考，不构成投资建议。",
    }
    (model_dir / "lgbm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("META", json.dumps({"model_version": model_version, "valid_metrics": valid_metrics, "test_metrics": metrics,
                               "latest": meta["latest_scores"], "top_features": meta["feature_importance_gain_top12"][:6]}, ensure_ascii=False), flush=True)
    print("MODEL_SAVED", str(model_path), "META_SAVED", str(model_dir / "lgbm_meta.json"), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true")
    ap.add_argument("--train-only", action="store_true")
    ap.add_argument("--force-fetch", action="store_true")
    ap.add_argument("--universe", type=int, default=150, help="HS300 里抽样训练股票数量（另加自选真实股）")
    ap.add_argument("--years", type=int, default=4, help="保留参数（腾讯接口固定返回最近640根日K）")
    args = ap.parse_args()
    init_db()
    if not args.train_only:
        fetch_panel(args.universe, args.years, force=args.force_fetch)
    if not args.fetch_only:
        train_and_score(args)


if __name__ == "__main__":
    main()
