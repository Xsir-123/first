# -*- coding: utf-8 -*-
"""生成演示数据（虚构代码/虚构行情，仅用于离线预览界面和模拟交易，不构成任何真实行情）。

用法:
    python scripts/seed_demo.py
之后可以:
    python scripts/backfill.py --codes 600519,000001,300750   # 拉真实自选数据
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import db_conn, init_db, log_fetch, now_str  # noqa: E402
from app.decision import generate_decision_card  # noqa: E402
from app.providers import sync_calendar  # noqa: E402

BENCH = "000300.SH"

# code, name, start_price, drift, vol, pe_base, pe_trend, pb_base
DEMO = [
    ("600001", "演示·趋势龙头", 55.0, 0.0028, 0.0075, 11.0, -0.32, 1.4),
    ("600002", "演示·成长先锋", 88.0, 0.0012, 0.015, 26.0, 0.22, 3.2),
    ("300001", "演示·动能回调", 42.0, 0.0004, 0.018, 20.0, -0.18, 2.1),
    ("000002", "演示·区间震荡", 18.0, 0.0000, 0.010, 15.0, 0.05, 1.3),
    ("601001", "演示·弱势整理", 26.0, -0.0010, 0.012, 20.0, 0.0, 0.9),
]


def _business_days(n: int) -> list[str]:
    today = dt.date.today()
    d = today
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    days = []
    cur = d
    while len(days) < n:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    return sorted(days)


def _gen_quotes(days: list[str], start: float, drift: float, vol: float, rng: random.Random) -> list[dict]:
    rows = []
    prev = start
    base_vol = rng.uniform(8_000_000, 30_000_000)
    for i, d in enumerate(days):
        # 加一点周期性使均线/MACD 有形态
        noise = rng.gauss(0, vol) + 0.0006 * (i % 23 - 11) / 11.0
        close = max(1.0, prev * (1.0 + drift + noise))
        o = prev * (1.0 + rng.gauss(0, vol * 0.35))
        h = max(o, close) * (1.0 + abs(rng.gauss(0, vol * 0.45)))
        l = min(o, close) * (1.0 - abs(rng.gauss(0, vol * 0.45)))
        vmul = 1.0 + rng.gauss(0, 0.25)
        if i >= len(days) - 3:
            vmul *= 1.55 if close >= prev else 0.9
        volume = max(1000.0, base_vol * vmul)
        rows.append({
            "trade_date": d, "open": round(o, 2), "high": round(h, 2), "low": round(l, 2),
            "close": round(close, 2), "pre_close": round(prev, 2),
            "volume": round(volume), "amount": round(volume * close, 2),
            "pct_chg": round((close / prev - 1.0) * 100.0, 2),
            "turnover_rate": round(max(0.2, rng.uniform(0.8, 6.0)), 2), "adj_factor": 1.0,
        })
        prev = close
    return rows


def _seed_paper_trades(reset: bool = False) -> None:
    """给默认模拟账户写入几笔演示交易，让净值曲线/持仓/盈亏有内容可看。"""
    from app import paper as paper_mod
    init_db()
    with db_conn() as conn:
        acc = conn.execute("SELECT * FROM paper_account WHERE name='默认模拟账户'").fetchone()
        if acc is None:
            conn.execute("INSERT INTO paper_account(name, initial_cash, created_at) VALUES(?,?,?)",
                         ("默认模拟账户", 100000.0, now_str()))
            acc = conn.execute("SELECT * FROM paper_account WHERE name='默认模拟账户'").fetchone()
        aid = acc["id"]
        cnt = conn.execute("SELECT COUNT(*) AS c FROM paper_order WHERE account_id=?", (aid,)).fetchone()["c"]
    if cnt > 0 and not reset:
        return
    if reset:
        with db_conn() as conn:
            conn.execute("DELETE FROM paper_order WHERE account_id=?", (aid,))
    days = _business_days(300)
    plan = [
        ("600001", "BUY", 200, days[-52]),
        ("300001", "BUY", 300, days[-38]),
        ("600001", "SELL", 100, days[-14]),
        ("600002", "BUY", 200, days[-7]),
    ]
    for code, side, qty, d in plan:
        try:
            paper_mod.place_order(aid, code, side, qty, trade_date=d, note="演示交易（虚构行情，非真实成交）", source="demo")
        except Exception as exc:
            print(f"  [demo paper] {code} {side} {qty} @ {d} 跳过: {exc}")


def seed(force: bool = False, reset_paper: bool = False) -> None:
    init_db()
    rng = random.Random(20261219)
    days = _business_days(300)
    with db_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM daily_quote WHERE code=?", (DEMO[0][0],)).fetchone()["c"]
    if existing and not force:
        print("演示行情已存在（如需重建请加 --force）")
    else:
        for code, name, start, drift, vol, pe_base, pe_trend, pb_base in DEMO:
            rows = _gen_quotes(days, start, drift, vol, rng)
            with db_conn() as conn:
                conn.execute(
                    "INSERT INTO stock_basic(code,name,exchange,industry,list_date,is_st,updated_at) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(code) DO UPDATE SET name=excluded.name, exchange=excluded.exchange, industry=excluded.industry, updated_at=excluded.updated_at",
                    (code, name, "SH" if code.startswith("6") else "SZ", "演示板块", "2010-01-01", 0, now_str()),
                )
                for r in rows:
                    conn.execute(
                        "INSERT INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code,trade_date) DO UPDATE SET "
                        "open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,pre_close=excluded.pre_close,"
                        "volume=excluded.volume,amount=excluded.amount,pct_chg=excluded.pct_chg,turnover_rate=excluded.turnover_rate,adj_factor=excluded.adj_factor",
                        (code, r["trade_date"], r["open"], r["high"], r["low"], r["close"], r["pre_close"],
                         r["volume"], r["amount"], r["pct_chg"], r["turnover_rate"], r["adj_factor"]),
                    )
                # 估值序列（近 260 日）：制造低位/高位分位差异
                pe = pe_base if pe_base > 0 else 20.0
                pb = pb_base
                vrows = []
                for i, d in enumerate(days[-260:]):
                    if pe_base > 0:
                        pe_i = max(0.5, pe * (1.0 + pe_trend * (i / 260.0 - 0.5) * 2 + rng.gauss(0, 0.03)))
                    else:
                        pe_i = pe_base + rng.gauss(0, 0.5)  # 负数（亏损）
                    pb_i = max(0.2, pb * (1.0 + 0.10 * (i / 260.0 - 0.5) * 2 + rng.gauss(0, 0.02)))
                    vrows.append((code, d, round(pe_i, 2), round(pb_i, 2)))
                conn.executemany(
                    "INSERT INTO valuation_daily(code,trade_date,pe_ttm,pb) VALUES(?,?,?,?) "
                    "ON CONFLICT(code,trade_date) DO UPDATE SET pe_ttm=excluded.pe_ttm, pb=excluded.pb", vrows,
                )
                conn.execute("INSERT OR IGNORE INTO watchlist(code,note,created_at) VALUES(?,?,?)",
                             (code, "演示数据（虚构行情，仅用于界面/模拟交易演示）", now_str()))
                # 演示数据下不启用前复权因子差异：raw = qfq
        # 基准指数（演示）
        bstart = 3800.0
        bprev = bstart
        brows = []
        for i, d in enumerate(days):
            bclose = bprev * (1.0 + 0.0011 + rng.gauss(0, 0.006))
            brows.append((d, round(bclose * 0.998, 2), round(max(bclose * 1.004, bprev), 2), round(min(bclose * 0.996, bprev), 2),
                          round(bclose, 2), round(bprev, 2), 1.0e9, 3.0e11, round((bclose / bprev - 1) * 100, 2), None, 1.0))
            bprev = bclose
        with db_conn() as conn:
            bench_exists = conn.execute("SELECT COUNT(*) AS c FROM daily_quote WHERE code=?", (BENCH,)).fetchone()["c"] > 0
            if not bench_exists:
                conn.execute("INSERT INTO stock_basic(code,name,exchange,industry,is_st,updated_at) VALUES(?,?,?,?,?,?) "
                             "ON CONFLICT(code) DO UPDATE SET name=excluded.name, exchange='INDEX', updated_at=excluded.updated_at",
                             (BENCH, "沪深300(演示)", "INDEX", "指数", 0, now_str()))
                for b in brows:
                    conn.execute(
                        "INSERT INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code,trade_date) DO UPDATE SET close=excluded.close, "
                        "open=excluded.open, high=excluded.high, low=excluded.low, pre_close=excluded.pre_close, pct_chg=excluded.pct_chg",
                        (BENCH, b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10]),
                    )
            # 默认模拟账户
            if conn.execute("SELECT COUNT(*) AS c FROM paper_account").fetchone()["c"] == 0:
                conn.execute("INSERT INTO paper_account(name, initial_cash, created_at) VALUES(?,?,?)",
                             ("默认模拟账户", 100000.0, now_str()))
        log_fetch("seed_demo", "", days[-1], "ok", len(demo_codes()), "演示虚构行情（非真实数据）")

    today = dt.date.today()
    try:
        sync_calendar(today - dt.timedelta(days=400), today + dt.timedelta(days=60))
    except Exception:
        pass
    print(f"演示数据已写入：{len(DEMO)} 只股票 + 沪深300(演示) + 默认模拟账户 100000 元")
    print("生成决策卡（规则，不使用 LLM）...")
    for code, name, *_ in DEMO:
        try:
            card = generate_decision_card(code, use_llm=False)
            print(f"  {code} {name}: {card['direction']} {card['total_score']} -> {card['final_action']} | {card['llm_status']}")
        except Exception as exc:
            print(f"  {code} 生成卡片失败: {exc}")
    _seed_paper_trades(reset=reset_paper)
    print("演示模拟交易已写入默认模拟账户（可在『模拟交易』页查看净值曲线与持仓）。")


def demo_codes() -> list[str]:
    return [x[0] for x in DEMO]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="重建演示行情（覆盖已有同名代码）")
    ap.add_argument("--reset-paper", action="store_true", help="重建默认模拟账户的演示委托记录")
    args = ap.parse_args()
    seed(force=args.force, reset_paper=args.reset_paper)
