# -*- coding: utf-8 -*-
"""LightGBM 横截面选股 v3：加入估值/行业/资金流/财务正交因子 + 验证集超参数搜索 + Walk-Forward/Holdout。

依赖数据（本地 SQLite）：
  ml_daily      腾讯前复权日K（2018-05 ~ 2026-12，359 只）
  ml_valuation  东财估值/行业历史（PE/PB/PS/PCF/PEG/市值/行业）
  ml_moneyflow  新浪资金流历史（r0_net/r0_ratio 等）
  ml_financial  财务摘要季度数据（按法定披露截止日近似 PIT）

原则：
  - 超参数只用 WF1/WF2/WF3 的验证折平均 RankIC 选择（含稳定性惩罚），绝不使用测试集或最终 Holdout；
  - 最终 Holdout（2026-07-01~2026-11-20）只报告一次；
  - 结果无论好坏如实写入 meta 与日志。

用法：
  python scripts/ml_train_v3.py            # 调参 + 最终训练（可能 6–10 分钟）
  python scripts/ml_train_v3.py --configs 12
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, init_db, now_str  # noqa: E402

TECH_FEATURES = [
    "ret1", "ret5", "ret10", "ret20", "ret60", "ret120", "ret240",
    "vol20", "vol60", "vol120", "downside_vol20", "max_dd60",
    "bias5", "bias10", "bias20", "bias60", "bias120", "ma20_slope", "ma60_slope",
    "rsi6", "rsi14", "macd_norm", "kdj_j", "boll_pos",
    "amp20", "up_ratio20", "log_vol20", "log_vol60", "vol_ratio5_20", "vol_ratio20_60",
    "vol_price_corr20", "dist_high120", "dist_low120", "dist_high240", "dist_low240",
    "beta60", "corr60",
]
VAL_FEATURES = ["val_pe", "val_pb", "val_ps", "val_pcf", "val_peg", "val_log_mv", "val_log_float_mv", "val_free_ratio"]
MF_FEATURES = ["mf_r0_ratio", "mf_r0_ratio_5", "mf_r0_ratio_20", "mf_r0_mom", "mf_pos_ratio20",
               "mf_net_ratio_5", "mf_flow_mv5", "mf_flow_mv20"]
FIN_FEATURES = ["fin_roe", "fin_gross_margin", "fin_net_margin", "fin_debt_ratio", "fin_revenue_yoy",
                "fin_net_profit_yoy", "fin_ocf_margin", "fin_log_revenue", "fin_eps", "fin_current_ratio"]
RANK_FEATURES = TECH_FEATURES + VAL_FEATURES + MF_FEATURES + FIN_FEATURES
IND_MAP = {"ret20": "ind_ret20", "ret60": "ind_ret60", "vol20": "ind_vol20",
           "val_pe": "ind_val_pe", "val_pb": "ind_val_pb", "val_ps": "ind_val_ps",
           "fin_roe": "ind_fin_roe", "fin_revenue_yoy": "ind_fin_revenue_yoy",
           "mf_r0_ratio_5": "ind_mf_r0_ratio_5", "val_log_mv": "ind_val_log_mv"}
IND_FEATURES = list(IND_MAP.values()) + ["ind_ret20_mean"]
MARKET_FEATURES = ["mkt_ret5", "mkt_ret20", "mkt_ret60", "mkt_vol20", "mkt_ma20_gap", "mkt_ma60_gap"]
CORE_COLS = ["ret20", "ret60", "vol20", "bias60"]


def _log(msg: str, logfile: str = "ml_train_v3.log") -> None:
    try:
        p = Path(get_data_dir()) / logfile
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass
    print(msg, flush=True)


def _rsi(c: pd.Series, n: int) -> pd.Series:
    delta = c.diff()
    gain = delta.clip(lower=0).rolling(n).mean()
    loss = (-delta).clip(lower=0).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0)


def build_panel_v3():
    init_db()
    with db_conn() as conn:
        px = pd.read_sql_query("SELECT trade_date,code,open,high,low,close,preclose,volume,pct_chg FROM ml_daily", conn)
        val = pd.read_sql_query("SELECT * FROM ml_valuation", conn)
        mf = pd.read_sql_query("SELECT * FROM ml_moneyflow", conn)
        fin = pd.read_sql_query("SELECT * FROM ml_financial", conn)
    if px.empty:
        raise RuntimeError("ml_daily 为空")
    bench = px[px["code"] == "000300"].sort_values("trade_date").copy().reset_index(drop=True)
    bc = bench["close"].astype(float)
    bench["mkt_ret1"] = bc.pct_change()
    bench["mkt_ret5"] = bc.pct_change(5)
    bench["mkt_ret20"] = bc.pct_change(20)
    bench["mkt_ret60"] = bc.pct_change(60)
    bench["mkt_vol20"] = bench["mkt_ret1"].rolling(20).std() * np.sqrt(252)
    bench["mkt_ma20_gap"] = bc / bc.rolling(20).mean() - 1
    bench["mkt_ma60_gap"] = bc / bc.rolling(60).mean() - 1
    bcols = ["trade_date", "mkt_ret1", "mkt_ret5", "mkt_ret20", "mkt_ret60", "mkt_vol20", "mkt_ma20_gap", "mkt_ma60_gap"]
    last_date = str(bench["trade_date"].max())

    val_by = {c: g.sort_values("trade_date") for c, g in val.groupby("code")}
    mf_by = {c: g.sort_values("trade_date") for c, g in mf.groupby("code")}
    fin_by = {c: g.sort_values("ann_date") for c, g in fin.groupby("code")}
    stocks = px[px["code"] != "000300"].copy()
    parts = []
    for _, g in stocks.groupby("code", sort=False):
        g = g.sort_values("trade_date").copy().reset_index(drop=True)
        if len(g) < 260:
            continue
        code = str(g["code"].iloc[0])
        c = g["close"].astype(float); h = g["high"].astype(float); l = g["low"].astype(float); v = g["volume"].astype(float)
        ret1 = c.pct_change()
        g["ret1"] = ret1
        for n in (5, 10, 20, 60, 120, 240):
            g[f"ret{n}"] = c.pct_change(n)
        g["vol20"] = ret1.rolling(20).std() * np.sqrt(252)
        g["vol60"] = ret1.rolling(60).std() * np.sqrt(252)
        g["vol120"] = ret1.rolling(120).std() * np.sqrt(252)
        g["downside_vol20"] = ret1.clip(upper=0).rolling(20).std() * np.sqrt(252)
        g["max_dd60"] = (c / c.rolling(60).max() - 1).rolling(60).min()
        for n in (5, 10, 20, 60, 120):
            ma = c.rolling(n).mean(); g[f"bias{n}"] = c / ma - 1
            if n == 20:
                g["ma20_slope"] = ma / ma.shift(5) - 1
            if n == 60:
                g["ma60_slope"] = ma / ma.shift(10) - 1
        g["rsi6"] = _rsi(c, 6); g["rsi14"] = _rsi(c, 14)
        ema12 = c.ewm(span=12, adjust=False).mean(); ema26 = c.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26; dea = dif.ewm(span=9, adjust=False).mean(); g["macd_norm"] = (dif - dea) / c
        low9 = l.rolling(9).min(); high9 = h.rolling(9).max()
        rsv = (c - low9) / (high9 - low9).replace(0, np.nan) * 100
        k = rsv.ewm(alpha=1 / 3, adjust=False).mean(); d_ = k.ewm(alpha=1 / 3, adjust=False).mean()
        g["kdj_j"] = (3 * k - 2 * d_) / 100.0
        std20 = c.rolling(20).std(); g["boll_pos"] = (c - c.rolling(20).mean()) / (2 * std20.replace(0, np.nan))
        g["amp20"] = ((h - l) / g["preclose"].replace(0, np.nan)).rolling(20).mean()
        g["up_ratio20"] = (g["pct_chg"] > 0).rolling(20).mean()
        g["log_vol20"] = np.log1p(v.rolling(20).mean()); g["log_vol60"] = np.log1p(v.rolling(60).mean())
        vol5 = v.rolling(5).mean(); vol20m = v.rolling(20).mean(); vol60m = v.rolling(60).mean()
        g["vol_ratio5_20"] = vol5 / vol20m.replace(0, np.nan); g["vol_ratio20_60"] = vol20m / vol60m.replace(0, np.nan)
        g["vol_price_corr20"] = ret1.rolling(20).corr(v.pct_change())
        g["dist_high120"] = c / h.rolling(120).max() - 1; g["dist_low120"] = c / l.rolling(120).min() - 1
        g["dist_high240"] = c / h.rolling(240).max() - 1; g["dist_low240"] = c / l.rolling(240).min() - 1
        g = g.merge(bench[bcols], on="trade_date", how="left").reset_index(drop=True)
        g["beta60"] = ret1.rolling(60).cov(g["mkt_ret1"]) / g["mkt_ret1"].rolling(60).var().replace(0, np.nan)
        g["corr60"] = ret1.rolling(60).corr(g["mkt_ret1"])
        g["fwd20"] = c.shift(-20) / c - 1

        # ---- 估值 / 行业 ----
        if code in val_by:
            vv = val_by[code][["trade_date", "board_name", "total_mv", "float_mv", "pe_ttm", "pb_mrq", "pcf_ttm", "ps_ttm", "peg", "free_shares", "total_shares"]].copy()
            vv = vv.rename(columns={"total_mv": "v_total_mv", "float_mv": "v_float_mv", "pe_ttm": "v_pe", "pb_mrq": "v_pb",
                                     "pcf_ttm": "v_pcf", "ps_ttm": "v_ps", "peg": "v_peg", "free_shares": "v_free", "total_shares": "v_total"})
            g = g.merge(vv, on="trade_date", how="left").reset_index(drop=True)
            g["val_pe"] = g["v_pe"]; g["val_pb"] = g["v_pb"]; g["val_ps"] = g["v_ps"]; g["val_pcf"] = g["v_pcf"]; g["val_peg"] = g["v_peg"]
            g["val_log_mv"] = np.log1p(g["v_total_mv"].clip(lower=0)); g["val_log_float_mv"] = np.log1p(g["v_float_mv"].clip(lower=0))
            g["val_free_ratio"] = g["v_free"] / g["v_total"].replace(0, np.nan)
            g["industry"] = g["board_name"].fillna("未知").replace("", "未知")
        else:
            for col in VAL_FEATURES + ["industry", "v_total_mv"]:
                g[col] = np.nan
            g["industry"] = "未知"; g["v_total_mv"] = np.nan

        # ---- 资金流 ----
        if code in mf_by:
            mm = mf_by[code][["trade_date", "r0_net", "r0_ratio", "ratioamount"]].copy()
            mm = mm.rename(columns={"r0_net": "mf_net", "r0_ratio": "mf_ratio", "ratioamount": "mf_amt_ratio"})
            g = g.merge(mm, on="trade_date", how="left").reset_index(drop=True)
            g["mf_r0_ratio"] = g["mf_ratio"]
            g["mf_r0_ratio_5"] = g["mf_ratio"].rolling(5).mean()
            g["mf_r0_ratio_20"] = g["mf_ratio"].rolling(20).mean()
            g["mf_r0_mom"] = g["mf_r0_ratio_5"] - g["mf_r0_ratio_20"]
            g["mf_pos_ratio20"] = (g["mf_net"] > 0).rolling(20).mean()
            g["mf_net_ratio_5"] = g["mf_amt_ratio"].rolling(5).mean()
            g["mf_flow_mv5"] = g["mf_net"].rolling(5).sum() / g["v_total_mv"]
            g["mf_flow_mv20"] = g["mf_net"].rolling(20).sum() / g["v_total_mv"]
        else:
            for col in MF_FEATURES:
                g[col] = np.nan

        # ---- 财务（按法定披露截止日 ann_date 做 as-of 对齐，保守 PIT）----
        if code in fin_by:
            ff = fin_by[code][["ann_date", "roe", "gross_margin", "net_margin", "debt_ratio", "revenue_yoy", "net_profit_yoy", "ocf", "revenue", "eps", "current_ratio"]].copy()
            ff = ff.rename(columns={"roe": "fin_roe", "gross_margin": "fin_gross_margin", "net_margin": "fin_net_margin",
                                    "debt_ratio": "fin_debt_ratio", "revenue_yoy": "fin_revenue_yoy", "net_profit_yoy": "fin_net_profit_yoy",
                                    "ocf": "fin_ocf", "revenue": "fin_revenue", "eps": "fin_eps", "current_ratio": "fin_current_ratio"})
            ff = ff.dropna(subset=["ann_date"]).sort_values("ann_date").drop_duplicates("ann_date", keep="last")
            g2 = g.sort_values("trade_date").copy()
            g2["_td"] = pd.to_datetime(g2["trade_date"], errors="coerce")
            ff = ff.copy()
            ff["_ad"] = pd.to_datetime(ff["ann_date"], errors="coerce")
            ff = ff.dropna(subset=["_ad"]).sort_values("_ad")
            g = pd.merge_asof(g2, ff, left_on="_td", right_on="_ad", direction="backward").drop(columns=["_td", "_ad"]).reset_index(drop=True)
            g["fin_ocf_margin"] = g["fin_ocf"] / g["fin_revenue"].where(g["fin_revenue"] > 0)
            g["fin_log_revenue"] = np.log1p(g["fin_revenue"].clip(lower=0))
        else:
            for col in FIN_FEATURES + ["ann_date"]:
                g[col] = np.nan
        parts.append(g)

    panel = pd.concat(parts, ignore_index=True)
    panel["industry"] = panel["industry"].fillna("未知").astype(str).replace("", "未知")
    # 行业内相对位置（先于全市场 rank，保留行业相对含义）
    for src, dst in IND_MAP.items():
        panel[dst] = panel.groupby(["trade_date", "industry"], observed=True)[src].rank(pct=True, method="average")
    panel["ind_ret20_mean"] = panel.groupby(["trade_date", "industry"], observed=True)["ret20"].transform("mean")
    # 全市场横截面分位标准化
    for f in RANK_FEATURES:
        panel[f] = panel.groupby("trade_date")[f].rank(pct=True, method="average")
    panel = panel.replace([np.inf, -np.inf], np.nan)

    # 标签：未来20日超额收益，横截面1%/99%缩尾
    panel["target"] = np.nan; panel["y_excess"] = np.nan
    for _, idx in panel.groupby("trade_date").groups.items():
        sub = panel.loc[idx]
        valid = sub["fwd20"].notna()
        if valid.sum() < 30:
            continue
        ex = sub.loc[valid, "fwd20"] - sub.loc[valid, "fwd20"].mean()
        lo, hi = ex.quantile(0.01), ex.quantile(0.99)
        panel.loc[ex.index, "y_excess"] = ex
        panel.loc[ex.index, "target"] = ex.clip(lo, hi)

    core_ok = panel[CORE_COLS].notna().all(axis=1)
    labeled_all = panel[panel["target"].notna() & core_ok].copy().sort_values(["trade_date", "code"]).reset_index(drop=True)
    all_features = RANK_FEATURES + IND_FEATURES + MARKET_FEATURES
    coverage = {f: float(labeled_all[f].notna().mean()) for f in all_features}
    selected = [f for f in all_features if coverage.get(f, 0) >= 0.20]
    _log("PANEL " + json.dumps({"rows": int(len(labeled_all)), "codes": int(labeled_all["code"].nunique()),
                                 "dates": int(labeled_all["trade_date"].nunique()), "range": [str(labeled_all["trade_date"].min()), str(labeled_all["trade_date"].max())],
                                 "features_total": len(all_features), "features_selected": len(selected)}, ensure_ascii=False), "ml_train_v3.log")
    _log("COVERAGE " + json.dumps({k: round(v, 2) for k, v in coverage.items() if v < 0.99}, ensure_ascii=False), "ml_train_v3.log")
    _log("DROPPED_LOW_COVERAGE " + json.dumps([f for f in all_features if f not in selected], ensure_ascii=False), "ml_train_v3.log")

    latest = panel[(panel["trade_date"] == last_date) & core_ok].copy().sort_values("code").reset_index(drop=True)
    _log(f"LATEST date={last_date} rows={len(latest)} target_overlap=({panel['target'].notna().sum()})", "ml_train_v3.log")
    return labeled_all, last_date, latest, selected, coverage


def rank_ic(pred: np.ndarray, df: pd.DataFrame) -> tuple[float, float, float]:
    t = pd.DataFrame({"d": df["trade_date"].values, "y": df["fwd20"].values, "p": np.asarray(pred, dtype=float)})
    ics = []
    for _, g in t.groupby("d"):
        if len(g) >= 10:
            icv = g["p"].corr(g["y"], method="spearman")
            if pd.notna(icv):
                ics.append(float(icv))
    if not ics:
        return 0.0, 0.0, 0.0
    s = pd.Series(ics, dtype=float)
    return float(s.mean()), float(s.mean() / s.std()) if s.std() else 0.0, float((s > 0).mean())


def evaluate(pred: np.ndarray, test: pd.DataFrame) -> dict:
    t = test.copy(); t["pred"] = pred
    ic, spreads, top_ex, hit = [], [], [], []
    for _, g in t.groupby("trade_date"):
        if len(g) < 10:
            continue
        icv = g["pred"].corr(g["fwd20"], method="spearman")
        if pd.notna(icv):
            ic.append(float(icv))
        qh, ql = g["pred"].quantile(0.8), g["pred"].quantile(0.2)
        top = g[g["pred"] >= qh]["fwd20"].mean(); bot = g[g["pred"] <= ql]["fwd20"].mean()
        spreads.append(float(top - bot)); top_ex.append(float(top - g["fwd20"].mean()))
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
    dates = sorted(t["trade_date"].unique()); rebal = dates[::20]
    port, bench_r = [], []
    for d in rebal:
        g = t[t["trade_date"] == d]
        if len(g) < 30:
            continue
        top_n = max(20, int(len(g) * 0.1))
        port.append(float(g.nlargest(top_n, "pred")["fwd20"].mean() - 0.002))
        bench_r.append(float(g["fwd20"].mean()))
    if port:
        p = np.array(port); b = np.array(bench_r)
        out["backtest_20d_rebalance"] = {
            "periods": int(len(p)), "dates": [str(rebal[0]), str(rebal[-1])],
            "top_decile_mean_period_return": float(p.mean()), "universe_equalweight_mean_period_return": float(b.mean()),
            "mean_period_excess": float((p - b).mean()), "win_rate_vs_universe": float((p > b).mean()),
            "cumulative_top_with_cost": float(np.prod(1 + p) - 1), "cumulative_universe": float(np.prod(1 + b) - 1),
            "cost_per_rebalance": 0.002,
        }
    return out


def _cutoff(dates, end_date: str, back: int = 20) -> str:
    prior = [d for d in dates if d <= end_date]
    if not prior:
        return "0000-00-00"
    return prior[max(0, len(prior) - 1 - back)]


def make_folds(panel: pd.DataFrame):
    dates = sorted(panel["trade_date"].unique())
    defs = [
        {"name": "WF1", "train_end": "2022-12-31", "valid_end": "2023-06-30", "test_end": "2024-06-30"},
        {"name": "WF2", "train_end": "2023-12-31", "valid_end": "2024-06-30", "test_end": "2025-06-30"},
        {"name": "WF3", "train_end": "2024-12-31", "valid_end": "2025-06-30", "test_end": "2026-06-30"},
        {"name": "HOLDOUT", "train_end": "2025-12-31", "valid_end": "2026-06-30", "test_end": "2026-12-31"},
    ]
    out = []
    for fd in defs:
        ct = _cutoff(dates, fd["train_end"], 20); cv = _cutoff(dates, fd["valid_end"], 20)
        tr = panel[panel["trade_date"] <= ct]
        va = panel[(panel["trade_date"] > ct) & (panel["trade_date"] <= cv)]
        te = panel[(panel["trade_date"] > fd["valid_end"]) & (panel["trade_date"] <= fd["test_end"])]
        out.append({"def": fd, "train": tr, "valid": va, "test": te})
    return out


def tune(lgb, folds, features, n_configs: int, logfile: str):
    rng = random.Random(20261219)
    space = {
        "learning_rate": [0.02, 0.03, 0.05],
        "num_leaves": [7, 15, 23, 31, 47, 63],
        "max_depth": [3, 4, 5, 6, 8],
        "min_child_samples": [100, 200, 400, 800, 1200],
        "feature_fraction": [0.45, 0.55, 0.65, 0.75, 0.85],
        "bagging_fraction": [0.6, 0.7, 0.8, 0.9],
        "lambda_l1": [0.0, 0.1, 0.5, 1.0],
        "lambda_l2": [0.1, 1.0, 5.0, 15.0, 30.0],
        "min_gain_to_split": [0.0, 0.02, 0.1],
    }
    configs = [
        {"learning_rate": 0.03, "num_leaves": 15, "max_depth": 4, "min_child_samples": 400, "feature_fraction": 0.7,
         "bagging_fraction": 0.8, "lambda_l1": 0.5, "lambda_l2": 5.0, "min_gain_to_split": 0.0},
    ]
    while len(configs) < n_configs:
        c = {k: rng.choice(v) for k, v in space.items()}
        if c["max_depth"] > 0 and (2 ** c["max_depth"]) < c["num_leaves"]:
            continue
        configs.append(c)
    results = []
    for i, cfg in enumerate(configs, 1):
        params = {"objective": "regression", "metric": "rmse", "boosting_type": "gbdt", "bagging_freq": 1,
                  "n_jobs": -1, "verbosity": -1, "random_state": 42, "max_bin": 127, **cfg}
        fold_ics, fold_icirs = [], []
        t0 = time.time()
        for f in folds[:3]:
            dtr = lgb.Dataset(f["train"][features], label=f["train"]["target"], free_raw_data=False)
            dva = lgb.Dataset(f["valid"][features], label=f["valid"]["target"], reference=dtr)
            model = lgb.train(params, dtr, num_boost_round=500, valid_sets=[dva],
                              callbacks=[lgb.early_stopping(40, verbose=False), lgb.log_evaluation(0)])
            bi = int(model.best_iteration or model.current_iteration())
            pred = model.predict(f["valid"][features], num_iteration=bi)
            ic, icir, _ = rank_ic(pred, f["valid"])
            fold_ics.append(ic); fold_icirs.append(icir)
        mean_ic = float(np.mean(fold_ics)); std_ic = float(np.std(fold_ics)); mean_icir = float(np.mean(fold_icirs))
        score = mean_ic - 0.25 * std_ic  # 稳定性惩罚
        rec = {"config_id": i, "params": cfg, "fold_valid_ic": fold_ics, "mean_valid_ic": mean_ic,
               "std_valid_ic": std_ic, "mean_valid_icir": mean_icir, "score": score, "elapsed_s": round(time.time() - t0, 1)}
        results.append(rec)
        _log(f"[tune {i}/{len(configs)}] mean_ic={mean_ic:.4f} std={std_ic:.4f} score={score:.4f} fold={[round(x,4) for x in fold_ics]} cfg={json.dumps(cfg)} t={rec['elapsed_s']}s", logfile)
        Path(get_data_dir(), "models").mkdir(parents=True, exist_ok=True)
        Path(get_data_dir(), "models", "lgbm_v3_tuning.json").write_text(
            json.dumps({"selection": "mean_valid_ic - 0.25*std_valid_ic over WF1-3 validation folds only", "results": results},
                       ensure_ascii=False, indent=2), encoding="utf-8")
    results_sorted = sorted(results, key=lambda r: -r["score"])
    return results_sorted


def main():
    import lightgbm as lgb
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", type=int, default=16)
    args = ap.parse_args()
    logp = Path(get_data_dir()) / "ml_train_v3.log"
    if logp.exists():
        logp.write_text("", encoding="utf-8")
    panel, last_date, latest, features, coverage = build_panel_v3()
    if panel["code"].nunique() < 80 or panel["trade_date"].nunique() < 300:
        raise RuntimeError("v3 面板数据不足")
    folds = make_folds(panel)
    for f in folds:
        _log(f"FOLD {f['def']['name']} train={f['train']['trade_date'].min()}..{f['train']['trade_date'].max()}({len(f['train'])}) valid={f['valid']['trade_date'].min()}..{f['valid']['trade_date'].max()}({len(f['valid'])}) test={f['test']['trade_date'].min()}..{f['test']['trade_date'].max()}({len(f['test'])})", "ml_train_v3.log")

    tuning = tune(lgb, folds, features, args.configs, "ml_train_v3.log")
    best = tuning[0]
    best_cfg = best["params"]
    _log(f"SELECTED config_id={best['config_id']} score={best['score']:.4f} valid_ic={best['mean_valid_ic']:.4f} params={json.dumps(best_cfg)}", "ml_train_v3.log")
    params = {"objective": "regression", "metric": "rmse", "boosting_type": "gbdt", "bagging_freq": 1,
              "n_jobs": -1, "verbosity": -1, "random_state": 42, "max_bin": 127, **best_cfg}

    fold_res = []; models = {}
    for f in folds:
        dtr = lgb.Dataset(f["train"][features], label=f["train"]["target"], free_raw_data=False)
        dva = lgb.Dataset(f["valid"][features], label=f["valid"]["target"], reference=dtr)
        model = lgb.train(params, dtr, num_boost_round=700, valid_sets=[dva],
                          callbacks=[lgb.early_stopping(50, verbose=False), lgb.log_evaluation(0)])
        bi = int(model.best_iteration or model.current_iteration())
        vm = evaluate(model.predict(f["valid"][features], num_iteration=bi), f["valid"])
        tm = evaluate(model.predict(f["test"][features], num_iteration=bi), f["test"])
        fold_res.append({"fold": f["def"]["name"], "best_iter": bi, "valid": vm, "test": tm})
        models[f["def"]["name"]] = (model, bi)
        _log(f"[final] {f['def']['name']} best_iter={bi} valid_IC={vm['rank_ic_mean']:.4f} test_IC={tm['rank_ic_mean']:.4f} test_excess={((tm.get('backtest_20d_rebalance') or {}).get('mean_period_excess'))}", "ml_train_v3.log")

    wf_tests = [r["test"] for r in fold_res[:3]]
    holdout = fold_res[3]["test"]
    def avg(key):
        vals = [x.get(key) for x in wf_tests if x.get(key) is not None]
        return float(np.mean(vals)) if vals else None
    wf_summary = {"config_id": best["config_id"], "fold_rank_ic_mean": [x.get("rank_ic_mean") for x in wf_tests],
                  "mean_rank_ic": avg("rank_ic_mean"), "mean_icir": avg("icir"),
                  "mean_rank_ic_positive_ratio": avg("rank_ic_positive_ratio"),
                  "mean_top20_minus_bottom20_20d": avg("top20pct_minus_bottom20pct_mean_20d"),
                  "mean_top20pct_excess_20d": avg("top20pct_excess_vs_universe_mean_20d"),
                  "backtest": [x.get("backtest_20d_rebalance") for x in wf_tests]}
    model_dir = Path(get_data_dir()) / "models"; model_dir.mkdir(parents=True, exist_ok=True)
    final_model, final_bi = models["HOLDOUT"]
    model_path = model_dir / "lgbm_rank_v3.txt"
    model_path.write_text(final_model.model_to_string(), encoding="utf-8")
    model_version = "lgbm_rank_v3_" + dt.datetime.now().strftime("%Y%m%d%H%M")

    latest_date = last_date; latest = latest.copy()
    if latest.empty:
        latest = panel[panel["trade_date"] == panel["trade_date"].max()].copy(); latest_date = str(latest["trade_date"].max())
    latest["score"] = final_model.predict(latest[features], num_iteration=final_bi)
    latest["rank"] = latest["score"].rank(ascending=False, method="min").astype(int)
    latest["percentile"] = latest["score"].rank(pct=True, method="average") * 100.0
    universe = int(len(latest))
    with db_conn() as conn:
        conn.execute("DELETE FROM ml_score")
        conn.executemany(
            "INSERT OR REPLACE INTO ml_score(code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            [(str(r["code"]), latest_date, model_version, float(r["score"]), float(r["score"]), int(r["rank"]), universe, float(r["percentile"]), now_str()) for r in latest.to_dict("records")])
    gain = final_model.feature_importance(importance_type="gain")
    fi = sorted(zip(features, [float(x) for x in gain]), key=lambda x: -x[1])[:15]
    meta = {
        "model_version": model_version, "trained_at": now_str(),
        "model_type": "LightGBM regression v3 · 未来20交易日横截面超额收益（量价/风险 + 估值/行业 + 资金流 + 财务 正交因子，验证集调参）",
        "target": "future_20d_return - cross_section_mean (winsorized 1%/99%)",
        "features": features, "feature_count": len(features),
        "feature_coverage": {k: round(v, 3) for k, v in coverage.items()},
        "feature_importance_gain_top12": [{"feature": k, "gain": round(v, 2)} for k, v in fi],
        "selected_config": f"config_id_{best['config_id']}", "selected_params": best_cfg,
        "tuning": {"selection": "mean_valid_ic - 0.25*std_valid_ic over WF1-3 validation only; test/holdout not used",
                   "n_configs": len(tuning), "top5": tuning[:5]},
        "walk_forward": wf_summary, "test_metrics": holdout,
        "holdout_definition": "最终 Holdout：训练 ≤2025-12-31（embargo 20 日），验证 2025-12-04~2026-06-01（早停），测试 2026-07-01~2026-11-20（报告一次，不参与调参）",
        "validation_metrics": fold_res[3]["valid"],
        "data": {"panel_samples": int(len(panel)), "stocks": int(panel["code"].nunique()), "feature_dates": int(panel["trade_date"].nunique()),
                 "range": [str(panel["trade_date"].min()), str(panel["trade_date"].max())], "last_raw_date": last_date},
        "latest_scores": {"trade_date": str(latest_date), "universe": universe, "stored": int(len(latest))},
        "data_sources": "腾讯前复权日K + 东财估值/行业历史 + 新浪资金流历史 + 新浪财务摘要（ann_date 用法定披露截止日近似 PIT）",
        "note": "超参数仅用 WF1-3 验证集选择；最终 Holdout 只报告。股票池为当前指数成分，仍存在幸存者偏差；财务公告日近似；不含涨跌停/停牌/容量约束。仅研究参考，不构成投资建议。",
    }
    (model_dir / "lgbm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    # 同时保留 v3 专用元数据副本，避免覆盖 v2 信息？当前 UI 读取 lgbm_meta.json（最新模型）
    (model_dir / "lgbm_meta_v3.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _log("META " + json.dumps({"model_version": model_version, "selected": best["config_id"], "selected_params": best_cfg,
                                "wf_ic": wf_summary["mean_rank_ic"], "wf_fold_ic": wf_summary["fold_rank_ic_mean"],
                                "holdout_ic": holdout.get("rank_ic_mean"), "holdout_excess": (holdout.get("backtest_20d_rebalance") or {}).get("mean_period_excess"),
                                "latest": meta["latest_scores"], "top_features": meta["feature_importance_gain_top12"][:8]}, ensure_ascii=False), "ml_train_v3.log")
    _log(f"MODEL_SAVED {model_path}", "ml_train_v3.log")


if __name__ == "__main__":
    main()
