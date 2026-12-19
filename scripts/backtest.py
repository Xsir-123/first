# -*- coding: utf-8 -*-
"""轻量规则回测（近似验证规则是否有边际信息，不构成收益承诺）。

- 对历史每个交易日：只用截至当日的数据计算指标 -> 规则打分（不含 LLM，不含估值维度）；
- 若规则方向为偏多/偏空，按“次日开盘买入/卖空假设”统计未来 5/10/20 个交易日的方向正确率与平均收益；
- 偏多：收益为正算对；偏空：收益为负算对（只做统计，不代表可做空获利）；
- 使用前复权价，未扣除交易费用（仅衡量信号方向，不衡量策略净值）。
用法:
    python scripts/backtest.py --years 1 --horizons 5,10,20
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import db_conn, init_db  # noqa: E402
from app.indicators import compute_indicators, latest_features  # noqa: E402
from app.scoring import score  # noqa: E402
from app.config import BENCHMARK_CODE  # noqa: E402


def _load(code: str) -> pd.DataFrame:
    with db_conn() as conn:
        rows = conn.execute("SELECT * FROM daily_quote WHERE code=? ORDER BY trade_date", (code,)).fetchall()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="", help="逗号分隔代码，默认全部自选")
    ap.add_argument("--years", type=float, default=1.0)
    ap.add_argument("--horizons", default="5,10,20")
    ap.add_argument("--warmup", type=int, default=70)
    args = ap.parse_args()
    horizons = [int(x.strip()) for x in args.horizons.split(",") if x.strip()]
    init_db()
    with db_conn() as conn:
        if args.codes:
            codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        else:
            codes = [r["code"] for r in conn.execute("SELECT code FROM watchlist ORDER BY code").fetchall()]
    if not codes:
        print("没有可回测的股票，请先添加自选")
        return

    # 基准只算一次
    bench_df = _load(BENCHMARK_CODE)
    bench_map = {}
    if not bench_df.empty and len(bench_df) >= 60:
        bdf = compute_indicators(bench_df)
        bfeats = {d: latest_features(bdf.iloc[:i + 1]) for i, d in enumerate(bdf["trade_date"])}
        bench_map = bfeats
    stats = {(st, h): {"n": 0, "win": 0, "sum": 0.0} for st in ("偏多", "偏空") for h in horizons}

    for code in codes:
        df = _load(code)
        if df.empty or len(df) <= args.warmup + max(horizons) + 2:
            print(f"[skip] {code}: 数据不足（需要至少 {args.warmup + max(horizons) + 2} 条日线）")
            continue
        ind = compute_indicators(df)
        # 截取最近 N 年
        dates = ind["trade_date"].tolist()
        cutoff = (pd.Timestamp(dates[-1]) - pd.DateOffset(years=0) - pd.Timedelta(days=int(365 * args.years))).strftime("%Y-%m-%d")
        start = max(args.warmup, next((i for i, d in enumerate(dates) if d >= cutoff), args.warmup))
        n = len(ind)
        adj_close = ind["adj_close"].astype(float).tolist()
        adj_open = (ind["open"].astype(float) * ind["adj_factor"].astype(float)).tolist()
        for i in range(start, n - max(horizons) - 1):
            feats = latest_features(ind.iloc[:i + 1])
            d = dates[i]
            bench_feats = bench_map.get(d)
            res = score(feats, None, bench_feats)
            if not res["available"] or res["direction"] == "中性":
                continue
            st = res["direction"]
            entry = adj_open[i + 1]
            if entry <= 0:
                continue
            for h in horizons:
                exit_px = adj_close[i + h]
                ret = (exit_px / entry - 1.0) * 100.0
                key = (st, h)
                stats[key]["n"] += 1
                stats[key]["sum"] += ret
                if (st == "偏多" and ret > 0) or (st == "偏空" and ret < 0):
                    stats[key]["win"] += 1

    print("规则方向信号回测（不含估值/LLM；次日开盘进，持有 h 日收盘出；前复权；未扣费）")
    print(f"{'方向':<6}{'持有日':>6}{'样本':>8}{'方向正确率':>12}{'平均收益%':>12}")
    for st in ("偏多", "偏空"):
        for h in horizons:
            s = stats[(st, h)]
            if s["n"] == 0:
                print(f"{st:<6}{h:>6}{0:>8}{'-':>12}{'-':>12}")
            else:
                print(f"{st:<6}{h:>6}{s['n']:>8}{s['win']/s['n']*100:>11.1f}%{s['sum']/s['n']:>12.2f}")
    print("说明：仅统计历史上规则方向与随后走势是否一致，用于检验规则有无边际信息；样本少时不要过度解读。")


if __name__ == "__main__":
    main()
