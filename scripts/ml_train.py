# -*- coding: utf-8 -*-
"""LightGBM 横截面多因子选股 v2（研究管线）。

改进点（相对 v1）：
  1) 更长历史：腾讯前复权日K，按 4 个截止日窗口拉取（约 2018-05 ~ 2026-12，~8.6 年）
  2) 更宽股票池：HS300 全部 300 只 + 中证500 随机抽样 100 只 + 自选真实股（~400 只）
  3) 更多因子（36 个量价/流动性/风险因子 + 6 个市场环境因子），按交易日做横截面分位标准化
  4) 严格 Walk-Forward（3 个滚动样本外折 + 1 个最终 Holdout），并在切分边界留 20 日 embargo 防标签泄漏
  5) 两个超参数配置只按验证集 RankIC 选择，测试集只用于最终报告，不参与调参

数据源：腾讯 newfqkline（https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get）
产物（本地 data/，不入 Git）：data/models/lgbm_rank_v2.txt、lgbm_meta.json；ml_score 最新打分。

用法：
    python scripts/ml_train.py --fetch-only --universe 400
    python scripts/ml_train.py --train-only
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

KLINE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
# 四次请求，按截止日各取最近 640 根（约 2.6 年/窗），并集覆盖 2018-05 ~ 2026-12
WINDOW_ENDS = ["2020-12-31", "2023-06-30", "2024-09-30", "2026-12-18"]

RAW_FEATURES = [
    "ret1", "ret5", "ret10", "ret20", "ret60", "ret120", "ret240",
    "vol20", "vol60", "vol120", "downside_vol20", "max_dd60",
    "bias5", "bias10", "bias20", "bias60", "bias120", "ma20_slope", "ma60_slope",
    "rsi6", "rsi14", "macd_norm", "kdj_j", "boll_pos",
    "amp20", "up_ratio20", "log_vol20", "log_vol60", "vol_ratio5_20", "vol_ratio20_60",
    "vol_price_corr20", "dist_high120", "dist_low120", "dist_high240", "dist_low240",
    "beta60", "corr60",
]
MARKET_FEATURES = ["mkt_ret5", "mkt_ret20", "mkt_ret60", "mkt_vol20", "mkt_ma20_gap", "mkt_ma60_gap"]
FEATURES = RAW_FEATURES + MARKET_FEATURES


def _log(msg: str, logfile: str = "ml_fetch.log") -> None:
    try:
        p = Path(get_data_dir()) / logfile
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass
    print(msg, flush=True)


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


def _fetch_window(sym: str, end_date: str, count: int = 640, retries: int = 2) -> list[list]:
    last = None
    for _ in range(retries + 1):
        try:
            r = httpx.get(KLINE_URL, params={"param": f"{sym},day,2018-01-01,{end_date},{count},qfq"},
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36",
                                   "Referer": "https://gu.qq.com/"}, timeout=20.0)
            r.raise_for_status()
            data = (r.json().get("data") or {}).get(sym) or {}
            kl = data.get("qfqday") or data.get("day") or []
            if kl:
                return kl
            last = RuntimeError("empty kline")
        except Exception as exc:
            last = exc
            time.sleep(0.6)
    raise RuntimeError(str(last)[:100])


def _load_name_lists() -> dict:
    p = Path(get_data_dir()) / "index_lists.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    import baostock as bs
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError("baostock 登录失败（仅用于取指数名单）")
    out = {}
    try:
        for fn in ("query_hs300_stocks", "query_zz500_stocks"):
            rs = getattr(bs, fn)(); rows = []
            while rs.error_code == "0" and rs.next():
                rows.append(rs.get_row_data())
            out[fn] = rows
    finally:
        bs.logout()
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def fetch_panel(universe_size: int, years: int = 9, force: bool = False) -> None:
    init_db()
    with db_conn() as conn:
        conn.execute("DELETE FROM ml_daily")
        conn.execute("DELETE FROM ml_score")
    logp = Path(get_data_dir()) / "ml_fetch.log"
    if logp.exists():
        logp.write_text("", encoding="utf-8")
    lists = _load_name_lists()
    hs = [r[1].split(".")[-1] for r in lists.get("query_hs300_stocks", []) if len(r) >= 2]
    zz = [r[1].split(".")[-1] for r in lists.get("query_zz500_stocks", []) if len(r) >= 2]
    random.Random(42).shuffle(zz)
    pool = list(dict.fromkeys(hs + zz))
    # 目标总数 universe_size；优先全部 HS300，其余从 ZZ500 补；另加自选真实股
    codes = pool[:universe_size]
    with db_conn() as conn:
        w = [r["code"] for r in conn.execute(
            "SELECT w.code FROM watchlist w LEFT JOIN stock_basic b ON b.code=w.code "
            "WHERE COALESCE(b.name,'') NOT LIKE '演示%'").fetchall()]
    for c in w:
        if c not in codes:
            codes.append(c)
    _log(f"[fetch] START target_codes={len(codes)} (hs300={len(hs)}, zz500_sample_used)")
    t0 = time.time()

    def work(code):
        try:
            merged = {}
            for end in WINDOW_ENDS:
                try:
                    items = _fetch_window(_sym6(code), end)
                except Exception:
                    continue  # 晚间上市的股票早期窗口为空，跳过该窗口继续
                for it in items:
                    if isinstance(it, list) and len(it) >= 6:
                        merged[str(it[0])[:10]] = it
            if not merged:
                raise RuntimeError("empty kline in all windows")
            rows = [merged[d] for d in sorted(merged.keys())]
            out = []
            prev = None
            for it in rows:
                d = str(it[0])[:10]
                o, c, h, l, v = _num(it[1]), _num(it[2]), _num(it[3]), _num(it[4]), _num(it[5])
                if c is None or c <= 0:
                    prev = c if c is not None else prev
                    continue
                pct = ((c / prev - 1) * 100) if prev else None
                out.append((code, d, o, h, l, c, prev, v, None, None, pct, None, None, None, None, 0, 1))
                prev = c
            return code, out, None
        except Exception as exc:
            return code, [], str(exc)[:100]

    # 基准指数 sh000300
    idx_batch = []
    try:
        merged = {}
        for end in WINDOW_ENDS:
            for it in _fetch_window("sh000300", end):
                if isinstance(it, list) and len(it) >= 6:
                    merged[str(it[0])[:10]] = it
        prev = None
        for d in sorted(merged.keys()):
            it = merged[d]
            o, c, h, l, v = _num(it[1]), _num(it[2]), _num(it[3]), _num(it[4]), _num(it[5])
            if c is None or c <= 0:
                continue
            pct = ((c / prev - 1) * 100) if prev else None
            idx_batch.append(("000300", d, o, h, l, c, prev, v, None, None, pct, None, None, None, None, 0, 1))
            prev = c
        with db_conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO ml_daily(code,trade_date,open,high,low,close,preclose,volume,amount,turn,pct_chg,"
                "pe_ttm,pb_mrq,ps_ttm,pcf_ttm,is_st,tradestatus) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", idx_batch)
        _log(f"[fetch] index sh000300 rows={len(idx_batch)} range=({idx_batch[0][1] if idx_batch else None},{idx_batch[-1][1] if idx_batch else None})")
    except Exception as exc:
        _log(f"[fetch] INDEX ERROR {type(exc).__name__}: {str(exc)[:100]}")

    fetched = 0; failed = []; done = 0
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
            if done % 25 == 0:
                _log(f"[fetch] {done}/{len(codes)} ok={fetched} failed={len(failed)} elapsed={time.time()-t0:.0f}s")
    _log("FETCH_DONE " + json.dumps({"codes": len(codes), "ok": fetched, "failed": len(failed), "elapsed_s": round(time.time() - t0, 1),
                                      "bar_range": [idx_batch[0][1] if idx_batch else None, idx_batch[-1][1] if idx_batch else None]}, ensure_ascii=False))
    if failed:
        _log("FAILED_SAMPLE " + str(failed[:8]))


def _rsi(c: pd.Series, n: int) -> pd.Series:
    delta = c.diff()
    gain = delta.clip(lower=0).rolling(n).mean()
    loss = (-delta).clip(lower=0).rolling(n).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(100.0)


def build_panel() -> tuple[pd.DataFrame, str, pd.DataFrame]:
    with db_conn() as conn:
        df = pd.read_sql_query("SELECT trade_date,code,open,high,low,close,preclose,volume,pct_chg FROM ml_daily", conn)
    if df.empty:
        raise RuntimeError("ml_daily 为空，请先 --fetch-only")
    bench = df[df["code"] == "000300"].sort_values("trade_date").copy()
    if bench.empty:
        raise RuntimeError("缺少 000300 基准数据")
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

    stocks = df[df["code"] != "000300"].copy()
    parts = []
    for _, g in stocks.groupby("code", sort=False):
        g = g.sort_values("trade_date").copy().reset_index(drop=True)
        if len(g) < 260:
            continue
        c = g["close"].astype(float); h = g["high"].astype(float); l = g["low"].astype(float); v = g["volume"].astype(float)
        ret1 = c.pct_change()
        g["ret1"] = ret1
        for n in (5, 10, 20, 60, 120, 240):
            g[f"ret{n}"] = c.pct_change(n)
        g["vol20"] = ret1.rolling(20).std() * np.sqrt(252)
        g["vol60"] = ret1.rolling(60).std() * np.sqrt(252)
        g["vol120"] = ret1.rolling(120).std() * np.sqrt(252)
        g["downside_vol20"] = ret1.clip(upper=0).rolling(20).std() * np.sqrt(252)
        dd = c / c.rolling(60).max() - 1
        g["max_dd60"] = dd.rolling(60).min()
        for n in (5, 10, 20, 60, 120):
            ma = c.rolling(n).mean()
            g[f"bias{n}"] = c / ma - 1
            if n == 20:
                g["ma20_slope"] = ma / ma.shift(5) - 1
            if n == 60:
                g["ma60_slope"] = ma / ma.shift(10) - 1
        g["rsi6"] = _rsi(c, 6); g["rsi14"] = _rsi(c, 14)
        ema12 = c.ewm(span=12, adjust=False).mean(); ema26 = c.ewm(span=26, adjust=False).mean()
        dif = ema12 - ema26; dea = dif.ewm(span=9, adjust=False).mean()
        g["macd_norm"] = (dif - dea) / c
        low9 = l.rolling(9).min(); high9 = h.rolling(9).max()
        rsv = (c - low9) / (high9 - low9).replace(0, np.nan) * 100
        k = rsv.ewm(alpha=1 / 3, adjust=False).mean(); d_ = k.ewm(alpha=1 / 3, adjust=False).mean()
        g["kdj_j"] = (3 * k - 2 * d_) / 100.0
        std20 = c.rolling(20).std()
        g["boll_pos"] = (c - c.rolling(20).mean()) / (2 * std20.replace(0, np.nan))
        g["amp20"] = ((h - l) / g["preclose"].replace(0, np.nan)).rolling(20).mean()
        g["up_ratio20"] = (g["pct_chg"] > 0).rolling(20).mean()
        g["log_vol20"] = np.log1p(v.rolling(20).mean())
        g["log_vol60"] = np.log1p(v.rolling(60).mean())
        vol5 = v.rolling(5).mean(); vol20m = v.rolling(20).mean(); vol60m = v.rolling(60).mean()
        g["vol_ratio5_20"] = vol5 / vol20m.replace(0, np.nan)
        g["vol_ratio20_60"] = vol20m / vol60m.replace(0, np.nan)
        g["vol_price_corr20"] = ret1.rolling(20).corr(v.pct_change())
        g["dist_high120"] = c / h.rolling(120).max() - 1
        g["dist_low120"] = c / l.rolling(120).min() - 1
        g["dist_high240"] = c / h.rolling(240).max() - 1
        g["dist_low240"] = c / l.rolling(240).min() - 1
        g = g.merge(bench[bcols], on="trade_date", how="left").reset_index(drop=True)
        g["beta60"] = ret1.rolling(60).cov(g["mkt_ret1"]) / g["mkt_ret1"].rolling(60).var().replace(0, np.nan)
        g["corr60"] = ret1.rolling(60).corr(g["mkt_ret1"])
        g["fwd20"] = c.shift(-20) / c - 1
        parts.append(g)
    panel = pd.concat(parts, ignore_index=True)

    # 横截面分位标准化（每个交易日内部排名到 0~1）；市场环境因子保留原始值作为 regime 上下文
    for f in RAW_FEATURES:
        panel[f] = panel.groupby("trade_date")[f].rank(pct=True, method="average")
    panel = panel.replace([np.inf, -np.inf], np.nan)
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

    miss = {f: int(panel[f].isna().sum()) for f in FEATURES}
    _log(f"DEBUG panel_rows={len(panel)} last_date={last_date} target_notna={int(panel['target'].notna().sum())} feature_missing={ {k:v for k,v in miss.items() if v>0} }", "ml_train.log")
    latest_frame = panel[(panel["trade_date"] == last_date) & panel[FEATURES].notna().all(axis=1)].copy().sort_values("code").reset_index(drop=True)
    need = FEATURES + ["target", "fwd20", "trade_date", "code"]
    labeled = panel.dropna(subset=need).sort_values(["trade_date", "code"]).reset_index(drop=True)
    _log(f"DEBUG latest_frame={len(latest_frame)} labeled={len(labeled)}", "ml_train.log")
    return labeled, last_date, latest_frame


CONFIGS = {
    "A_shallow": {"objective": "regression", "metric": "rmse", "learning_rate": 0.03, "num_leaves": 15, "max_depth": 4,
                  "min_child_samples": 400, "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.7,
                  "reg_alpha": 0.5, "reg_lambda": 5.0, "n_jobs": -1, "verbosity": -1, "random_state": 42},
    "B_medium": {"objective": "regression", "metric": "rmse", "learning_rate": 0.03, "num_leaves": 31, "max_depth": 5,
                 "min_child_samples": 200, "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.8,
                 "reg_alpha": 0.1, "reg_lambda": 1.0, "n_jobs": -1, "verbosity": -1, "random_state": 42},
}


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
    port, bench = [], []
    for d in rebal:
        g = t[t["trade_date"] == d]
        if len(g) < 30:
            continue
        top_n = max(20, int(len(g) * 0.1))
        port.append(float(g.nlargest(top_n, "pred")["fwd20"].mean() - 0.002))
        bench.append(float(g["fwd20"].mean()))
    if port:
        p = np.array(port); b = np.array(bench)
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
    idx = len(prior) - 1 - back
    return prior[max(0, idx)]


def train_and_score(args) -> None:
    import lightgbm as lgb

    panel, last_raw_date, latest_frame = build_panel()
    dates = sorted(panel["trade_date"].unique())
    _log(f"PANEL samples={len(panel)} codes={panel['code'].nunique()} dates={len(dates)} range=({dates[0]}..{dates[-1]})", "ml_train.log")
    if len(dates) < 300 or panel["code"].nunique() < 80:
        raise RuntimeError("训练面板太小，无法做 walk-forward")
    fold_defs = [
        {"name": "WF1", "train_end": "2022-12-31", "valid_end": "2023-06-30", "test_end": "2024-06-30"},
        {"name": "WF2", "train_end": "2023-12-31", "valid_end": "2024-06-30", "test_end": "2025-06-30"},
        {"name": "WF3", "train_end": "2024-12-31", "valid_end": "2025-06-30", "test_end": "2026-06-30"},
        {"name": "HOLDOUT", "train_end": "2025-12-31", "valid_end": "2026-06-30", "test_end": "2026-12-31"},
    ]
    fold_data = []
    for fd in fold_defs:
        ct = _cutoff(dates, fd["train_end"], 20)
        cv = _cutoff(dates, fd["valid_end"], 20)
        tr = panel[panel["trade_date"] <= ct]
        va = panel[(panel["trade_date"] > ct) & (panel["trade_date"] <= cv)]
        te = panel[(panel["trade_date"] > fd["valid_end"]) & (panel["trade_date"] <= fd["test_end"])]
        if len(tr) < 500 or len(va) < 100 or len(te) < 100:
            raise RuntimeError(f"{fd['name']} 切分样本不足: train={len(tr)} valid={len(va)} test={len(te)}")
        fold_data.append({"def": fd, "train": tr, "valid": va, "test": te})
        _log(f"FOLD {fd['name']} train={tr['trade_date'].min()}..{tr['trade_date'].max()}({len(tr)}) valid={va['trade_date'].min()}..{va['trade_date'].max()}({len(va)}) test={te['trade_date'].min()}..{te['trade_date'].max()}({len(te)})", "ml_train.log")

    results = {}; models = {}
    for cfg_name, params in CONFIGS.items():
        fold_res = []
        for f in fold_data:
            dtrain = lgb.Dataset(f["train"][FEATURES], label=f["train"]["target"], free_raw_data=False)
            dvalid = lgb.Dataset(f["valid"][FEATURES], label=f["valid"]["target"], reference=dtrain)
            model = lgb.train(params, dtrain, num_boost_round=700, valid_sets=[dvalid],
                              callbacks=[lgb.early_stopping(50, verbose=False), lgb.log_evaluation(0)])
            bi = int(model.best_iteration or model.current_iteration())
            vpred = model.predict(f["valid"][FEATURES], num_iteration=bi)
            vm = evaluate(vpred, f["valid"])
            tpred = model.predict(f["test"][FEATURES], num_iteration=bi)
            tm = evaluate(tpred, f["test"])
            fold_res.append({"fold": f["def"]["name"], "best_iter": bi, "valid": vm, "test": tm})
            models[(cfg_name, f["def"]["name"])] = (model, bi)
            _log(f"  [{cfg_name}] {f['def']['name']} best_iter={bi} valid_IC={vm['rank_ic_mean']} test_IC={tm['rank_ic_mean']} test_excess={((tm.get('backtest_20d_rebalance') or {}).get('mean_period_excess'))}", "ml_train.log")
        # 用三折验证平均 RankIC 选择配置（不能用测试集选）
        wf_valid_ic = float(np.mean([r["valid"]["rank_ic_mean"] for r in fold_res[:3] if r["valid"]["rank_ic_mean"] is not None]))
        results[cfg_name] = {"fold_res": fold_res, "wf_valid_ic_mean": wf_valid_ic}

    best_cfg = max(results.keys(), key=lambda k: results[k]["wf_valid_ic_mean"])
    _log(f"SELECTED config by walk-forward VALID RankIC: {best_cfg} (valid_ic_mean={results[best_cfg]['wf_valid_ic_mean']:.4f})", "ml_train.log")

    # 汇总测试结果（只报告，不再据此选模型/调参）
    wf_tests = [r["test"] for r in results[best_cfg]["fold_res"][:3]]
    holdout = results[best_cfg]["fold_res"][3]["test"]
    def _avg(key):
        vals = [x.get(key) for x in wf_tests if x.get(key) is not None]
        return float(np.mean(vals)) if vals else None
    wf_summary = {"config": best_cfg,
                  "fold_rank_ic_mean": [x.get("rank_ic_mean") for x in wf_tests],
                  "mean_rank_ic": _avg("rank_ic_mean"), "mean_icir": _avg("icir"),
                  "mean_rank_ic_positive_ratio": _avg("rank_ic_positive_ratio"),
                  "mean_top20_minus_bottom20_20d": _avg("top20pct_minus_bottom20pct_mean_20d"),
                  "mean_top20pct_excess_20d": _avg("top20pct_excess_vs_universe_mean_20d"),
                  "backtest": [x.get("backtest_20d_rebalance") for x in wf_tests]}
    all_configs = {name: {"wf_valid_ic_mean": v["wf_valid_ic_mean"],
                          "per_fold_valid_ic": [r["valid"]["rank_ic_mean"] for r in v["fold_res"]],
                          "per_fold_test_ic": [r["test"]["rank_ic_mean"] for r in v["fold_res"]]} for name, v in results.items()}

    # 最终模型 = HOLDOUT 折选中的配置（训练到 2025-12-31，验证 2026H1，测试 2026-07~11）
    final_model, final_best_iter = models[(best_cfg, "HOLDOUT")]
    model_dir = Path(get_data_dir()) / "models"; model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / "lgbm_rank_v2.txt"
    model_path.write_text(final_model.model_to_string(), encoding="utf-8")

    model_version = "lgbm_rank_v2_" + dt.datetime.now().strftime("%Y%m%d%H%M")
    latest_date = last_raw_date; latest = latest_frame.copy()
    if latest.empty:
        latest_date = str(panel["trade_date"].max()); latest = panel[panel["trade_date"] == latest_date].copy()
    latest["score"] = final_model.predict(latest[FEATURES], num_iteration=final_best_iter)
    latest["rank"] = latest["score"].rank(ascending=False, method="min").astype(int)
    latest["percentile"] = latest["score"].rank(pct=True, method="average") * 100.0
    universe = int(len(latest))
    with db_conn() as conn:
        conn.execute("DELETE FROM ml_score")
        conn.executemany(
            "INSERT OR REPLACE INTO ml_score(code,trade_date,model_version,score,predicted_return,rank,universe,percentile,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(str(r["code"]), latest_date, model_version, float(r["score"]), float(r["score"]), int(r["rank"]), universe,
              float(r["percentile"]), now_str()) for r in latest.to_dict("records")])
    gain = final_model.feature_importance(importance_type="gain")
    fi = sorted(zip(FEATURES, [float(x) for x in gain]), key=lambda x: -x[1])[:15]
    meta = {
        "model_version": model_version, "trained_at": now_str(),
        "model_type": "LightGBM regression v2 · 预测未来20交易日横截面超额收益（量价/流动性/风险+市场环境因子，横截面分位标准化）",
        "target": "future_20d_return - cross_section_mean (winsorized 1%/99%)",
        "features": FEATURES, "feature_importance_gain_top12": [{"feature": k, "gain": round(v, 2)} for k, v in fi],
        "selected_config": best_cfg, "configs": CONFIGS, "all_configs_wf_valid_test": all_configs,
        "walk_forward": wf_summary, "test_metrics": holdout,
        "holdout_definition": "最终 Holdout：训练 ≤2025-12-31（含 embargo），验证 2026-01~2026-06（早停），测试 2026-07-01~2026-11-20（真实样本外）",
        "validation_metrics": results[best_cfg]["fold_res"][3]["valid"],
        "data": {"panel_samples": int(len(panel)), "stocks": int(panel["code"].nunique()), "feature_dates": int(len(dates)),
                 "range": [dates[0], dates[-1]], "last_raw_date": last_raw_date},
        "latest_scores": {"trade_date": str(latest_date), "universe": universe, "stored": int(len(latest))},
        "data_source": "腾讯 newfqkline 前复权日K（4 个截止日窗口并集 ≈2018-05~2026-12）；股票池 = HS300 全部 + 中证500 随机100 + 自选真实股",
        "note": "Walk-forward 与 Holdout 结果为真实样本外；股票池为当前指数成分，存在幸存者偏差；不含交易成本滑点以外的涨跌停/停牌/容量约束；不构成投资建议。",
    }
    (model_dir / "lgbm_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _log("META " + json.dumps({"model_version": model_version, "best_cfg": best_cfg, "wf_summary": {k: v for k, v in wf_summary.items() if k != "backtest"},
                               "holdout_IC": holdout.get("rank_ic_mean"), "holdout_excess": (holdout.get("backtest_20d_rebalance") or {}).get("mean_period_excess"),
                               "latest": meta["latest_scores"], "top_features": meta["feature_importance_gain_top12"][:8]}, ensure_ascii=False), "ml_train.log")
    _log(f"MODEL_SAVED {model_path} | META {model_dir / 'lgbm_meta.json'}", "ml_train.log")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch-only", action="store_true")
    ap.add_argument("--train-only", action="store_true")
    ap.add_argument("--universe", type=int, default=400, help="HS300+ZZ500 抽样总股票数（再加自选真实股）")
    ap.add_argument("--years", type=int, default=9, help="保留参数")
    args = ap.parse_args()
    init_db()
    if not args.train_only:
        fetch_panel(args.universe, args.years)
    if not args.fetch_only:
        train_and_score(args)


if __name__ == "__main__":
    main()
