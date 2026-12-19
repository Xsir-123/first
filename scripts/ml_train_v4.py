# -*- coding: utf-8 -*-
"""v4 短线二分类实验（challenger；不替换 v3 生产模型）。

目标（来自 BV1BD421H7DT / whale-quant ch08-02 思路，但用我们严格口径重做）：
    未来 5 个交易日：max(high_{t+1..t+5}) / close_t - 1 > +6%
    且 min(low_{t+1..t+5}) / close_t - 1 > -3%  →  label=1，否则 0。

关键纪律：
  - 不覆盖 v3：v3 的 lgbm_meta.json / ml_score / lgbm_rank_v3.txt 保持原样；
  - 同一套数据、80 个特征、同样的 WF1-3 + 最终 Holdout 日期与 20 日 embargo，只改目标/模型；
  - 超参数只在 WF1-3 验证折选（按验证集 Top10% 精确率 lift 的均值−0.25*标准差），
    测试集与最终 Holdout 只报告，不参与调参；阈值/选股只用概率排序（Top10%/Top20），不在测试集调阈值；
  - 评估：PR-AUC、ROC-AUC、Top10% 精确率/召回率/lift（对照正样本基准率）、5 个交易日调仓（扣 0.2%/期）
    的 close-to-close 收益，以及视频文章里的止盈 5%/止损 3%（同日双触保守按止损）规则模拟；
  - 预测时剔除涨停近似（close ≥ high）的股票（视频可交易性过滤）。

用法：
    python scripts/ml_train_v4.py --configs 12
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import rankdata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, init_db, now_str  # noqa: E402

# 特征定义与 v3 完全一致（80 个）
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

LABEL_MAX_RET = 0.06   # 视频代码 6% 容错（旁白说 5%）
LABEL_MIN_RET = -0.03
TAKE_PROFIT = 0.05
STOP_LOSS = -0.03
COST = 0.002


def _log(msg: str) -> None:
    try:
        p = Path(get_data_dir()) / "ml_v4.log"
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


def build_panel_v4():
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
    for n in (5, 20, 60):
        bench[f"mkt_ret{n}"] = bc.pct_change(n)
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

        # ---- v4 标签：未来5日冲高且回撤受控（基于今日收盘） ----
        fut_hi = pd.concat([h.shift(-i) for i in range(1, 6)], axis=1)
        fut_lo = pd.concat([l.shift(-i) for i in range(1, 6)], axis=1)
        fmax = fut_hi.max(axis=1); fmin = fut_lo.min(axis=1)
        g["fwd_high_max"] = fmax / c - 1.0
        g["fwd_low_min"] = fmin / c - 1.0
        g["fwd5_ret"] = c.shift(-5) / c - 1.0
        valid_future = c.shift(-5).notna() & fmax.notna() & fmin.notna()
        g["label"] = ((g["fwd_high_max"] > LABEL_MAX_RET) & (g["fwd_low_min"] > LABEL_MIN_RET)).astype(float)
        g.loc[~valid_future, "label"] = np.nan
        # 止盈5%/止损3% 规则模拟：先到先触发；同日双触保守按止损；无触发出场按第5日收盘；扣 0.2% 往返
        entry = c
        exit_ret = pd.Series(np.nan, index=g.index)
        pending = pd.Series(True, index=g.index)
        for i in range(1, 6):
            hi_i = h.shift(-i); lo_i = l.shift(-i)
            sl_hit = lo_i <= entry * (1 + STOP_LOSS) + 1e-9
            tp_hit = hi_i >= entry * (1 + TAKE_PROFIT) - 1e-9
            hit = pending & (sl_hit | tp_hit) & hi_i.notna() & lo_i.notna()
            exit_ret.loc[hit] = np.where(sl_hit.loc[hit], STOP_LOSS, TAKE_PROFIT)
            pending = pending & ~hit
        rem = pending & valid_future
        exit_ret.loc[rem] = g.loc[rem, "fwd5_ret"]
        g["rule_ret_net"] = exit_ret - COST
        g.loc[~valid_future, ["fwd_high_max", "fwd_low_min", "fwd5_ret", "rule_ret_net"]] = np.nan

        # ---- 估值 / 行业（同 v3） ----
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

        # ---- 资金流（同 v3） ----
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

        # ---- 财务（真实 NOTICE_DATE -> ann_date，as-of 对齐；同 v3） ----
        if code in fin_by:
            ff = fin_by[code][["ann_date", "roe", "gross_margin", "net_margin", "debt_ratio", "revenue_yoy", "net_profit_yoy", "ocf", "revenue", "eps", "current_ratio"]].copy()
            ff = ff.rename(columns={"roe": "fin_roe", "gross_margin": "fin_gross_margin", "net_margin": "fin_net_margin",
                                    "debt_ratio": "fin_debt_ratio", "revenue_yoy": "fin_revenue_yoy", "net_profit_yoy": "fin_net_profit_yoy",
                                    "ocf": "fin_ocf", "revenue": "fin_revenue", "eps": "fin_eps", "current_ratio": "fin_current_ratio"})
            ff = ff.dropna(subset=["ann_date"]).sort_values("ann_date").drop_duplicates("ann_date", keep="last")
            g2 = g.sort_values("trade_date").copy(); g2["_td"] = pd.to_datetime(g2["trade_date"], errors="coerce")
            ff = ff.copy(); ff["_ad"] = pd.to_datetime(ff["ann_date"], errors="coerce"); ff = ff.dropna(subset=["_ad"]).sort_values("_ad")
            g = pd.merge_asof(g2, ff, left_on="_td", right_on="_ad", direction="backward").drop(columns=["_td", "_ad"]).reset_index(drop=True)
            g["fin_ocf_margin"] = g["fin_ocf"] / g["fin_revenue"].where(g["fin_revenue"] > 0)
            g["fin_log_revenue"] = np.log1p(g["fin_revenue"].clip(lower=0))
        else:
            for col in FIN_FEATURES + ["ann_date"]:
                g[col] = np.nan
        parts.append(g)

    panel = pd.concat(parts, ignore_index=True)
    panel["industry"] = panel["industry"].fillna("未知").astype(str).replace("", "未知")
    for src, dst in IND_MAP.items():
        panel[dst] = panel.groupby(["trade_date", "industry"], observed=True)[src].rank(pct=True, method="average")
    panel["ind_ret20_mean"] = panel.groupby(["trade_date", "industry"], observed=True)["ret20"].transform("mean")
    for f in RANK_FEATURES:
        panel[f] = panel.groupby("trade_date")[f].rank(pct=True, method="average")
    panel = panel.replace([np.inf, -np.inf], np.nan)

    core_ok = panel[CORE_COLS].notna().all(axis=1)
    labeled_all = panel[panel["label"].notna() & core_ok].copy().sort_values(["trade_date", "code"]).reset_index(drop=True)
    all_features = RANK_FEATURES + IND_FEATURES + MARKET_FEATURES
    coverage = {f: float(labeled_all[f].notna().mean()) for f in all_features}
    selected = [f for f in all_features if coverage.get(f, 0) >= 0.20]
    base_rate = float(labeled_all["label"].mean())
    _log("V4_PANEL " + json.dumps({"rows": int(len(labeled_all)), "codes": int(labeled_all["code"].nunique()),
                                    "dates": int(labeled_all["trade_date"].nunique()),
                                    "range": [str(labeled_all["trade_date"].min()), str(labeled_all["trade_date"].max())],
                                    "features": len(selected), "positive_rate": round(base_rate, 4),
                                    "rule_ret_mean_net": round(float(labeled_all["rule_ret_net"].mean()), 5),
                                    "fwd5_ret_mean": round(float(labeled_all["fwd5_ret"].mean()), 5)}, ensure_ascii=False))
    _log("V4_DROPPED " + json.dumps([f for f in all_features if f not in selected], ensure_ascii=False))
    latest = panel[(panel["trade_date"] == last_date) & core_ok].copy().sort_values("code").reset_index(drop=True)
    _log(f"V4_LATEST date={last_date} rows={len(latest)}")
    return labeled_all, last_date, latest, selected, coverage


def roc_auc(y: np.ndarray, s: np.ndarray) -> float:
    y = np.asarray(y, dtype=float); n1 = y.sum(); n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return 0.5
    r = rankdata(s, method="average")
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def average_precision(y: np.ndarray, s: np.ndarray) -> float:
    y = np.asarray(y, dtype=float)
    order = np.argsort(-np.asarray(s, dtype=float), kind="mergesort")
    ys = y[order]
    tp = np.cumsum(ys); fp = np.cumsum(1 - ys)
    prec = tp / (tp + fp)
    rec = tp / max(ys.sum(), 1e-12)
    return float(np.sum(np.diff(np.concatenate([[0.0], rec])) * prec))


def topk_metrics(pred: np.ndarray, df: pd.DataFrame, frac: float = 0.10) -> dict:
    t = pd.DataFrame({"d": df["trade_date"].values, "y": df["label"].values.astype(float), "p": np.asarray(pred, dtype=float)})
    pred_pos = 0.0; tp = 0.0; n_rows = 0; pos_total = t["y"].sum(); daily_prec = []
    for _, g in t.groupby("d"):
        if len(g) < 20:
            continue
        n = max(1, int(math.ceil(len(g) * frac)))
        picks = g.nlargest(n, "p")
        k = int(picks["y"].sum())
        tp += k; pred_pos += len(picks); n_rows += len(g)
        daily_prec.append(k / len(picks))
        pos_total -= 0  # placeholder
    base = float(t["y"].mean()) if len(t) else 0.0
    precision = tp / pred_pos if pred_pos else 0.0
    recall = tp / float(t["y"].sum()) if t["y"].sum() > 0 else 0.0
    return {"frac": frac, "precision": float(precision), "recall": float(recall),
            "lift": float(precision / base) if base > 0 else None, "base_rate": base,
            "daily_precision_mean": float(np.mean(daily_prec)) if daily_prec else None,
            "picked": int(pred_pos)}


def evaluate_v4(pred: np.ndarray, df: pd.DataFrame) -> dict:
    t = df.copy(); t["pred"] = pred
    y = t["label"].values.astype(float)
    top10 = topk_metrics(pred, t, 0.10)
    top20 = topk_metrics(pred, t, 0.20)
    out = {
        "test_dates": int(t["trade_date"].nunique()), "test_samples": int(len(t)),
        "positive_rate": float(y.mean()) if len(y) else None,
        "roc_auc": roc_auc(y, pred) if len(y) and y.std() > 0 else None,
        "pr_auc": average_precision(y, pred) if len(y) else None,
        "top10pct": top10, "top20pct": top20,
        "accuracy_at_0_5": float(((np.asarray(pred) >= 0.5) == (y == 1)).mean()) if len(y) else None,
        "predicted_positive_ratio_at_0_5": float((np.asarray(pred) >= 0.5).mean()) if len(y) else None,
    }
    # 每 5 个交易日调仓的 5 日持有收益（非重叠），Top10% 等权，剔除近似涨停（close>=high）
    dates = sorted(t["trade_date"].unique()); rebal = dates[::5]
    fwd_p, uni_p, rule_p, uni_rule, win_fwd, win_rule = [], [], [], [], [], []
    hit_rates = []
    for d in rebal:
        g = t[t["trade_date"] == d]
        if len(g) < 30:
            continue
        n = max(20, int(len(g) * 0.10))
        picks = g.nlargest(n, "pred")
        # 可交易性过滤：剔除 close>=high（涨停近似）；若全被过滤则跳过
        tradable = picks[picks["close"] < picks["high"] - 1e-9]
        if len(tradable) == 0:
            tradable = picks
        fp = float(tradable["fwd5_ret"].mean() - COST)
        bp = float(g["fwd5_ret"].mean() - COST)
        fr = float(tradable["rule_ret_net"].mean())
        br = float(g["rule_ret_net"].mean())
        fwd_p.append(fp); uni_p.append(bp); rule_p.append(fr); uni_rule.append(br)
        win_fwd.append(float(fp > bp)); win_rule.append(float(fr > br))
        hit_rates.append(float(tradable["label"].mean()))
    if fwd_p:
        a = np.array(fwd_p); b = np.array(uni_p); ar = np.array(rule_p); br = np.array(uni_rule)
        out["backtest_5d_rebalance"] = {
            "periods": int(len(a)), "dates": [str(rebal[0]), str(rebal[-1])],
            "picks_per_period_mean": None,
            "top_decile_fwd5_net_mean": float(a.mean()), "universe_fwd5_net_mean": float(b.mean()),
            "mean_period_excess_fwd5": float((a - b).mean()), "win_rate_fwd5": float(np.mean(win_fwd)),
            "top_decile_fwd5_cumulative_net": float(np.prod(1 + a) - 1), "universe_fwd5_cumulative_net": float(np.prod(1 + b) - 1),
            "top_decile_hit_rate_mean": float(np.mean(hit_rates)),
            "rule_tp5_sl3_top_mean_net": float(ar.mean()), "rule_tp5_sl3_universe_mean_net": float(br.mean()),
            "rule_mean_period_excess": float((ar - br).mean()), "rule_win_rate": float(np.mean(win_rule)),
            "rule_cumulative_top_net": float(np.prod(1 + ar) - 1), "rule_cumulative_universe_net": float(np.prod(1 + br) - 1),
            "cost_per_period": COST,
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
        out.append({"def": fd, "train": panel[panel["trade_date"] <= ct],
                    "valid": panel[(panel["trade_date"] > ct) & (panel["trade_date"] <= cv)],
                    "test": panel[(panel["trade_date"] > fd["valid_end"]) & (panel["trade_date"] <= fd["test_end"])]})
    return out


def tune_v4(lgb, folds, features, n_configs: int):
    rng = random.Random(20261220)
    space = {
        "learning_rate": [0.02, 0.03, 0.05],
        "num_leaves": [15, 23, 31, 47, 63],
        "max_depth": [3, 4, 5, 6, 8],
        "min_child_samples": [100, 200, 400, 800],
        "feature_fraction": [0.5, 0.6, 0.7, 0.85],
        "bagging_fraction": [0.7, 0.8, 0.9],
        "lambda_l1": [0.0, 0.1, 0.5, 1.0],
        "lambda_l2": [1.0, 5.0, 15.0, 30.0],
        "is_unbalance": [False, True],
    }
    configs = [{"learning_rate": 0.03, "num_leaves": 31, "max_depth": 5, "min_child_samples": 200,
                "feature_fraction": 0.7, "bagging_fraction": 0.8, "lambda_l1": 0.1, "lambda_l2": 5.0, "is_unbalance": False}]
    while len(configs) < n_configs:
        c = {k: rng.choice(v) for k, v in space.items()}
        if (2 ** c["max_depth"]) < c["num_leaves"]:
            continue
        configs.append(c)
    results = []
    for i, cfg in enumerate(configs, 1):
        params = {"objective": "binary", "metric": "binary_logloss", "boosting_type": "gbdt", "bagging_freq": 1,
                  "n_jobs": -1, "verbosity": -1, "random_state": 42, "max_bin": 127, **cfg}
        v_lifts, v_prs, v_rocs, v_precs, v_recs = [], [], [], [], []
        t0 = time.time()
        for f in folds[:3]:
            dtr = lgb.Dataset(f["train"][features], label=f["train"]["label"], free_raw_data=False)
            dva = lgb.Dataset(f["valid"][features], label=f["valid"]["label"], reference=dtr)
            model = lgb.train(params, dtr, num_boost_round=500, valid_sets=[dva],
                              callbacks=[lgb.early_stopping(40, verbose=False), lgb.log_evaluation(0)])
            bi = int(model.best_iteration or model.current_iteration())
            pred = model.predict(f["valid"][features], num_iteration=bi)
            y = f["valid"]["label"].values.astype(float)
            top = topk_metrics(pred, f["valid"], 0.10)
            v_lifts.append(top["lift"] or 0.0); v_precs.append(top["precision"]); v_recs.append(top["recall"])
            v_prs.append(average_precision(y, pred)); v_rocs.append(roc_auc(y, pred))
        mean_lift = float(np.mean(v_lifts)); std_lift = float(np.std(v_lifts))
        rec = {"config_id": i, "params": cfg, "fold_valid_lift": v_lifts, "mean_valid_lift": mean_lift,
               "std_valid_lift": std_lift, "mean_valid_pr_auc": float(np.mean(v_prs)), "mean_valid_roc_auc": float(np.mean(v_rocs)),
               "fold_valid_precision": v_precs, "fold_valid_recall": v_recs,
               "score": mean_lift - 0.25 * std_lift, "elapsed_s": round(time.time() - t0, 1)}
        results.append(rec)
        _log(f"[v4 tune {i}/{len(configs)}] lift={mean_lift:.3f} std={std_lift:.3f} score={rec['score']:.3f} pr_auc={rec['mean_valid_pr_auc']:.4f} roc={rec['mean_valid_roc_auc']:.4f} fold_lift={[round(x,2) for x in v_lifts]} t={rec['elapsed_s']}s cfg={json.dumps(cfg)}")
        Path(get_data_dir(), "models").mkdir(parents=True, exist_ok=True)
        Path(get_data_dir(), "models", "lgbm_v4_tuning.json").write_text(
            json.dumps({"selection": "mean_valid_top10_lift - 0.25*std over WF1-3 validation only", "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    return sorted(results, key=lambda r: -r["score"])


def main():
    import lightgbm as lgb
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", type=int, default=12)
    args = ap.parse_args()
    logp = Path(get_data_dir()) / "ml_v4.log"
    if logp.exists():
        logp.write_text("", encoding="utf-8")
    panel, last_date, latest, features, coverage = build_panel_v4()
    if panel["code"].nunique() < 80 or panel["trade_date"].nunique() < 300:
        raise RuntimeError("v4 面板数据不足")
    folds = make_folds(panel)
    for f in folds:
        _log(f"V4_FOLD {f['def']['name']} train={f['train']['trade_date'].min()}..{f['train']['trade_date'].max()}({len(f['train'])},pos={f['train']['label'].mean():.3f}) valid={f['valid']['trade_date'].min()}..{f['valid']['trade_date'].max()}({len(f['valid'])},pos={f['valid']['label'].mean():.3f}) test={f['test']['trade_date'].min()}..{f['test']['trade_date'].max()}({len(f['test'])},pos={f['test']['label'].mean():.3f})")

    tuning = tune_v4(lgb, folds, features, args.configs)
    best = tuning[0]; best_cfg = best["params"]
    _log(f"V4_SELECTED config_id={best['config_id']} score={best['score']:.4f} lift={best['mean_valid_lift']:.3f} pr_auc={best['mean_valid_pr_auc']:.4f} params={json.dumps(best_cfg)}")
    params = {"objective": "binary", "metric": "binary_logloss", "boosting_type": "gbdt", "bagging_freq": 1,
              "n_jobs": -1, "verbosity": -1, "random_state": 42, "max_bin": 127, **best_cfg}

    fold_res = []; models = {}
    for f in folds:
        dtr = lgb.Dataset(f["train"][features], label=f["train"]["label"], free_raw_data=False)
        dva = lgb.Dataset(f["valid"][features], label=f["valid"]["label"], reference=dtr)
        model = lgb.train(params, dtr, num_boost_round=600, valid_sets=[dva],
                          callbacks=[lgb.early_stopping(40, verbose=False), lgb.log_evaluation(0)])
        bi = int(model.best_iteration or model.current_iteration())
        vm = evaluate_v4(model.predict(f["valid"][features], num_iteration=bi), f["valid"])
        tm = evaluate_v4(model.predict(f["test"][features], num_iteration=bi), f["test"])
        fold_res.append({"fold": f["def"]["name"], "best_iter": bi, "valid": vm, "test": tm})
        models[f["def"]["name"]] = (model, bi)
        _log(f"[v4 final] {f['def']['name']} best_iter={bi} valid_lift={vm['top10pct']['lift']:.3f} valid_pr={vm['pr_auc']:.4f} test_lift={tm['top10pct']['lift']:.3f} test_pr={tm['pr_auc']:.4f} test_roc={tm['roc_auc']:.4f} test_excess_fwd5={((tm.get('backtest_5d_rebalance') or {}).get('mean_period_excess_fwd5'))} test_rule_excess={((tm.get('backtest_5d_rebalance') or {}).get('rule_mean_period_excess'))}")

    wf_tests = [r["test"] for r in fold_res[:3]]; holdout = fold_res[3]["test"]
    def avg_d(rows, path):
        vals = []
        for x in rows:
            cur = x
            for k in path:
                cur = (cur or {}).get(k) if isinstance(cur, dict) else None
            if cur is not None and isinstance(cur, (int, float)):
                vals.append(float(cur))
        return float(np.mean(vals)) if vals else None
    wf_summary = {"config_id": best["config_id"],
                  "fold_top10_precision": [x["top10pct"]["precision"] for x in wf_tests],
                  "fold_top10_lift": [x["top10pct"]["lift"] for x in wf_tests],
                  "fold_pr_auc": [x["pr_auc"] for x in wf_tests], "fold_roc_auc": [x["roc_auc"] for x in wf_tests],
                  "mean_top10_precision": avg_d(wf_tests, ["top10pct", "precision"]),
                  "mean_top10_lift": avg_d(wf_tests, ["top10pct", "lift"]),
                  "mean_top10_recall": avg_d(wf_tests, ["top10pct", "recall"]),
                  "mean_pr_auc": avg_d(wf_tests, ["pr_auc"]), "mean_roc_auc": avg_d(wf_tests, ["roc_auc"]),
                  "fold_excess_fwd5": [((x.get("backtest_5d_rebalance") or {}).get("mean_period_excess_fwd5")) for x in wf_tests],
                  "fold_excess_rule": [((x.get("backtest_5d_rebalance") or {}).get("rule_mean_period_excess")) for x in wf_tests],
                  "backtest": [x.get("backtest_5d_rebalance") for x in wf_tests]}

    model_dir = Path(get_data_dir()) / "models"; model_dir.mkdir(parents=True, exist_ok=True)
    final_model, final_bi = models["HOLDOUT"]
    model_path = model_dir / "lgbm_v4_short.txt"
    model_path.write_text(final_model.model_to_string(), encoding="utf-8")
    model_version = "lgbm_v4_short_" + dt.datetime.now().strftime("%Y%m%d%H%M")

    # 最新交易日概率（仅实验输出，不写生产 ml_score、不覆盖 v3 meta）
    latest = latest.copy()
    latest["prob"] = final_model.predict(latest[features], num_iteration=final_bi)
    latest["rank"] = latest["prob"].rank(ascending=False, method="min").astype(int)
    latest["percentile"] = latest["prob"].rank(pct=True, method="average") * 100.0
    latest_out = {str(r["code"]): {"prob": float(r["prob"]), "rank": int(r["rank"]), "percentile": float(r["percentile"])}
                  for r in latest.to_dict("records")}
    (model_dir / "lgbm_v4_latest.json").write_text(json.dumps({"trade_date": last_date, "model_version": model_version, "scores": latest_out}, ensure_ascii=False, indent=2), encoding="utf-8")

    gain = final_model.feature_importance(importance_type="gain")
    fi = sorted(zip(features, [float(x) for x in gain]), key=lambda x: -x[1])[:15]
    meta = {
        "experiment": "v4_short_term_binary_challenger", "model_version": model_version, "trained_at": now_str(),
        "role": "challenger；不替换 v3，不改 ml_score / lgbm_meta.json / 前端；仅当通过预先门槛才考虑上线",
        "task": "binary classification：未来5交易日 max(high)/close_t-1 > 0.06 且 min(low)/close_t-1 > -0.03 → label=1",
        "label_rule": {"max_ret": LABEL_MAX_RET, "min_ret": LABEL_MIN_RET, "horizon": 5, "note": "视频代码用6%容错（口播5%），损失条件>-3%；此处照代码6%/-3%固定，未在测试集调"},
        "trade_rule": {"take_profit": TAKE_PROFIT, "stop_loss": STOP_LOSS, "cost_roundtrip": COST,
                       "note": "规则模拟：持有5日；先触止盈+5%或止损-3%；同日双触保守按止损；无触按第5日收盘；扣0.2%往返；未建模涨跌停无法成交/停牌/滑点"},
        "features": features, "feature_count": len(features),
        "selected_config": f"config_id_{best['config_id']}", "selected_params": best_cfg,
        "tuning": {"selection": "mean_valid_top10_lift - 0.25*std over WF1-3 validation only; holdout/test not used",
                   "n_configs": len(tuning), "top5": tuning[:5]},
        "walk_forward": wf_summary, "holdout_metrics": holdout,
        "holdout_definition": "同 v3 最终 Holdout：训练≤2025-12-31（20日embargo），验证2025-12-04~2026-06-01（早停），测试2026-07-01~2026-11-20，只报告一次",
        "data": {"panel_samples": int(len(panel)), "stocks": int(panel["code"].nunique()), "feature_dates": int(panel["trade_date"].nunique()),
                 "range": [str(panel["trade_date"].min()), str(panel["trade_date"].max())], "last_raw_date": last_date,
                 "positive_rate": float(panel["label"].mean())},
        "feature_importance_gain_top12": [{"feature": k, "gain": round(v, 2)} for k, v in fi],
        "latest_scoring": {"trade_date": last_date, "universe": int(len(latest)), "version": model_version,
                           "note": "实验输出仅在 data/models/lgbm_v4_latest.json；未写入生产 ml_score，未改 UI"},
        "note": "同 v3 的 80 特征/359只/相同折与 embargo；股票池为当前指数成分仍存在幸存者偏差；结果若弱则仅研究，不构成投资建议。",
    }
    (model_dir / "lgbm_v4_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _log("V4_META " + json.dumps({"model_version": model_version, "selected": best["config_id"],
                                   "wf_lift": wf_summary["mean_top10_lift"], "wf_pr_auc": wf_summary["mean_pr_auc"],
                                   "wf_roc_auc": wf_summary["mean_roc_auc"], "wf_fold_lift": wf_summary["fold_top10_lift"],
                                   "wf_fold_excess_fwd5": wf_summary["fold_excess_fwd5"], "wf_fold_excess_rule": wf_summary["fold_excess_rule"],
                                   "holdout_lift": holdout["top10pct"]["lift"], "holdout_pr_auc": holdout["pr_auc"], "holdout_roc_auc": holdout["roc_auc"],
                                   "holdout_excess_fwd5": (holdout.get("backtest_5d_rebalance") or {}).get("mean_period_excess_fwd5"),
                                   "holdout_excess_rule": (holdout.get("backtest_5d_rebalance") or {}).get("rule_mean_period_excess"),
                                   "top_features": meta["feature_importance_gain_top12"][:8]}, ensure_ascii=False))
    _log(f"V4_SAVED {model_path} | {model_dir / 'lgbm_v4_meta.json'}")


if __name__ == "__main__":
    main()
