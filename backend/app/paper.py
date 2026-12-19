# -*- coding: utf-8 -*-
"""模拟交易（同花顺式模拟炒股简化版）。

规则（按 A 股实际约束建模）：
- T+1：当日买入的股份当日不可卖出；次一交易日（按委托日期变化）解锁全部持仓；
- 买入数量须为 100 股整数倍；卖出同样按 100 股整数倍（本工具不处理零股）；
- 成交价：委托交易日该股的收盘价（盘后模拟委托）；该日无行情（停牌/非交易日）则拒绝；
- 费用：佣金 万2.5（最低 5 元，双向）、过户费 0.001%（双向）、印花税 0.05%（仅卖出）；
- 不支持融资融券、不支持做空、不支持分红送股（模拟期内按价格变动计算盈亏）。
- 所有持仓与现金由委托流水按时间顺序重算，保证可追溯、可回放。
"""
from __future__ import annotations

import bisect
import re
import sqlite3
from typing import Optional

from .config import (COMMISSION_RATE, MIN_COMMISSION, STAMP_DUTY_RATE, TRANSFER_FEE_RATE)
from .db import db_conn, now_str
from .providers import normalize_code


class PaperError(ValueError):
    pass


def _round2(x: float) -> float:
    return round(float(x) + 1e-9, 2)


def calc_fee(side: str, price: float, qty: int) -> float:
    amount = price * qty
    commission = max(MIN_COMMISSION, amount * COMMISSION_RATE)
    transfer = amount * TRANSFER_FEE_RATE
    stamp = amount * STAMP_DUTY_RATE if side == "SELL" else 0.0
    return _round2(commission + transfer + stamp)


def _get_account(conn, account_id: int):
    acc = conn.execute("SELECT * FROM paper_account WHERE id=?", (account_id,)).fetchone()
    if acc is None:
        raise PaperError(f"模拟账户 {account_id} 不存在")
    return acc


def _load_orders(conn, account_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM paper_order WHERE account_id=? ORDER BY trade_date ASC, id ASC", (account_id,)
    ).fetchall()
    return [dict(r) for r in rows]


def _replay(initial_cash: float, orders: list[dict]) -> dict:
    """按时间顺序重放委托，得到现金、持仓（qty/sellable/avg_cost）、已实现盈亏。"""
    cash = float(initial_cash)
    positions: dict[str, dict] = {}
    realized = 0.0
    prev_date: Optional[str] = None
    for o in orders:
        d = o["trade_date"]
        if prev_date is not None and d != prev_date:
            for p in positions.values():
                p["sellable"] = p["qty"]
        prev_date = d
        price = float(o["price"])
        qty = int(o["qty"])
        amount = price * qty
        fee = float(o.get("fee") or 0.0)
        pos = positions.get(o["code"])
        if o["side"] == "BUY":
            total = amount + fee
            if cash + 1e-6 < total:
                raise PaperError(f"可用资金不足：需要 {total:.2f}，可用 {cash:.2f}")
            cash -= total
            if pos is None:
                positions[o["code"]] = {"qty": qty, "sellable": 0, "avg_cost": price}
            else:
                new_qty = pos["qty"] + qty
                pos["avg_cost"] = (pos["avg_cost"] * pos["qty"] + amount) / new_qty
                pos["qty"] = new_qty
        elif o["side"] == "SELL":
            if pos is None or pos["qty"] < qty:
                raise PaperError("持仓不足，无法卖出")
            if pos["sellable"] < qty:
                raise PaperError(f"T+1 限制：当日买入的股份不可卖出（可卖 {pos['sellable']} 股）")
            realized += (price - pos["avg_cost"]) * qty - fee
            cash += amount - fee
            pos["qty"] -= qty
            pos["sellable"] -= qty
            if pos["qty"] == 0:
                del positions[o["code"]]
        else:
            raise PaperError(f"未知委托方向: {o['side']}")
    return {"cash": cash, "positions": positions, "realized": realized}


def _latest_price(conn, code: str, on_or_before: Optional[str] = None) -> Optional[tuple[float, str]]:
    if on_or_before:
        r = conn.execute(
            "SELECT close, trade_date FROM daily_quote WHERE code=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
            (code, on_or_before),
        ).fetchone()
    else:
        r = conn.execute(
            "SELECT close, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (code,)
        ).fetchone()
    if r is None or r["close"] is None:
        return None
    return float(r["close"]), r["trade_date"]


def _name(conn, code: str) -> str:
    r = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
    return r["name"] if r and r["name"] else code


# ---------------------------------------------------------------------------
# 账户
# ---------------------------------------------------------------------------

def create_account(name: str, initial_cash: float) -> dict:
    name = (name or "").strip()
    if not name:
        raise PaperError("账户名称不能为空")
    if len(name) > 50:
        raise PaperError("账户名称过长（最多 50 字）")
    try:
        initial_cash = float(initial_cash)
    except Exception:
        raise PaperError("初始资金必须是数字")
    if initial_cash < 1000:
        raise PaperError("初始资金至少 1000 元")
    if initial_cash > 1e12:
        raise PaperError("初始资金过大")
    try:
        with db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO paper_account(name, initial_cash, created_at) VALUES(?,?,?)",
                (name, _round2(initial_cash), now_str()),
            )
            aid = int(cur.lastrowid)
    except sqlite3.IntegrityError:
        raise PaperError(f"同名模拟账户已存在：{name}")
    return get_account_detail(aid)


def _summarize(conn, acc) -> dict:
    orders = _load_orders(conn, acc["id"])
    rep = _replay(acc["initial_cash"], orders)
    market_value = 0.0
    for code, p in rep["positions"].items():
        lp = _latest_price(conn, code)
        price = lp[0] if lp else p["avg_cost"]
        market_value += price * p["qty"]
    cash = _round2(rep["cash"])
    total_asset = _round2(cash + market_value)
    initial = float(acc["initial_cash"])
    return {
        "id": acc["id"], "name": acc["name"], "initial_cash": initial, "cash": cash,
        "market_value": _round2(market_value), "total_asset": total_asset,
        "total_return_pct": _round2((total_asset / initial - 1) * 100) if initial else 0.0,
        "realized_pnl": _round2(rep["realized"]),
        "created_at": acc["created_at"], "position_count": len(rep["positions"]),
        "order_count": len(orders),
    }


def list_accounts() -> list[dict]:
    with db_conn() as conn:
        accs = conn.execute("SELECT * FROM paper_account ORDER BY id").fetchall()
        return [_summarize(conn, a) for a in accs]


# ---------------------------------------------------------------------------
# 下单
# ---------------------------------------------------------------------------

def place_order(account_id: int, code: str, side: str, qty: int, trade_date: Optional[str] = None,
                note: str = "", source: str = "manual") -> dict:
    code = normalize_code(code)
    side = str(side or "").upper()
    if side not in ("BUY", "SELL"):
        raise PaperError("side 只能是 BUY 或 SELL")
    try:
        qty = int(qty)
    except Exception:
        raise PaperError("qty 必须是整数")
    if qty <= 0:
        raise PaperError("委托数量必须大于 0")
    if qty % 100 != 0:
        raise PaperError("A 股委托数量须为 100 股的整数倍")
    if trade_date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(trade_date)):
            raise PaperError("trade_date 格式应为 YYYY-MM-DD")
    with db_conn() as conn:
        acc = _get_account(conn, account_id)
        orders = _load_orders(conn, account_id)
        if trade_date:
            q = conn.execute("SELECT close, trade_date FROM daily_quote WHERE code=? AND trade_date=?",
                             (code, trade_date)).fetchone()
            if q is None or q["close"] is None:
                raise PaperError(f"{code} 在 {trade_date} 没有行情（停牌或非交易日）")
        else:
            q = conn.execute(
                "SELECT close, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (code,)
            ).fetchone()
            if q is None or q["close"] is None:
                raise PaperError(f"{code} 还没有行情数据，无法模拟成交")
        td = q["trade_date"]
        price = float(q["close"])
        if orders and td < orders[-1]["trade_date"]:
            raise PaperError("不能插入早于已有委托的交易日（为保持 T+1 结算顺序）")
        amount = _round2(price * qty)
        fee = calc_fee(side, price, qty)
        cand = {"code": code, "side": side, "qty": qty, "price": price, "trade_date": td, "fee": fee}
        # 校验：含新委托的完整重放
        _replay(acc["initial_cash"], orders + [cand])
        cur = conn.execute(
            "INSERT INTO paper_order(account_id,code,side,qty,price,trade_date,fee,amount,note,source,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, code, side, qty, price, td, fee, amount, (note or "")[:200], source, now_str()),
        )
        oid = int(cur.lastrowid)
        name = _name(conn, code)
        order = dict(conn.execute("SELECT * FROM paper_order WHERE id=?", (oid,)).fetchone())
        order["name"] = name
    return order


# ---------------------------------------------------------------------------
# 账户详情 / 净值曲线
# ---------------------------------------------------------------------------

def _equity_curve(conn, initial_cash: float, orders: list[dict]) -> list[dict]:
    if not orders:
        return []
    start = orders[0]["trade_date"]
    codes = sorted({o["code"] for o in orders})
    bench_rows = conn.execute(
        "SELECT trade_date, close FROM daily_quote WHERE code='000300.SH' AND trade_date>=? ORDER BY trade_date",
        (start,),
    ).fetchall()
    if bench_rows:
        dates = [r["trade_date"] for r in bench_rows]
        bench_map = {r["trade_date"]: float(r["close"]) for r in bench_rows if r["close"] is not None}
    else:
        dates = sorted({o["trade_date"] for o in orders})
        bench_map = {}
    # 用持仓股票的最后行情日期补齐到最新（若无指数数据）
    price_series: dict[str, tuple[list[str], list[float]]] = {}
    for c in codes:
        rows = conn.execute(
            "SELECT trade_date, close FROM daily_quote WHERE code=? ORDER BY trade_date", (c,)
        ).fetchall()
        price_series[c] = ([r["trade_date"] for r in rows], [float(r["close"]) for r in rows])

    def price_asof(c: str, d: str) -> Optional[float]:
        ds, ps = price_series.get(c, ([], []))
        i = bisect.bisect_right(ds, d) - 1
        return ps[i] if i >= 0 else None

    bench_first = next((bench_map[d] for d in dates if d in bench_map), None)
    out = []
    for d in dates:
        sub = [o for o in orders if o["trade_date"] <= d]
        rep = _replay(initial_cash, sub)
        val = rep["cash"]
        for c, p in rep["positions"].items():
            px = price_asof(c, d) or p["avg_cost"]
            val += px * p["qty"]
        row = {"date": d, "equity": _round2(val), "benchmark": None}
        if bench_first and d in bench_map:
            row["benchmark"] = _round2(initial_cash * bench_map[d] / bench_first)
        out.append(row)
    return out


def get_account_detail(account_id: int) -> dict:
    with db_conn() as conn:
        acc = _get_account(conn, account_id)
        orders = _load_orders(conn, account_id)
        rep = _replay(acc["initial_cash"], orders)
        positions = []
        market_value = 0.0
        unrealized_total = 0.0
        for code, p in sorted(rep["positions"].items()):
            lp = _latest_price(conn, code)
            price, price_date = (lp if lp else (p["avg_cost"], ""))
            mv = price * p["qty"]
            pnl = (price - p["avg_cost"]) * p["qty"]
            market_value += mv
            unrealized_total += pnl
            positions.append({
                "code": code, "name": _name(conn, code), "qty": p["qty"], "sellable": p["sellable"],
                "avg_cost": round(p["avg_cost"], 4), "price": round(price, 2), "price_date": price_date,
                "market_value": _round2(mv), "unrealized_pnl": _round2(pnl),
                "pnl_pct": _round2((price / p["avg_cost"] - 1) * 100) if p["avg_cost"] else 0.0,
            })
        cash = _round2(rep["cash"])
        total_asset = _round2(cash + market_value)
        initial = float(acc["initial_cash"])
        orders_out = []
        for o in orders:
            oo = dict(o)
            oo["name"] = _name(conn, o["code"])
            orders_out.append(oo)
        curve = _equity_curve(conn, initial, orders)
        # 绩效指标
        peak = -1.0
        max_dd = 0.0
        for pt in curve:
            v = pt["equity"]
            peak = max(peak, v)
            if peak > 0:
                max_dd = max(max_dd, (peak - v) / peak)
        metrics = {
            "total_return_pct": _round2((total_asset / initial - 1) * 100) if initial else 0.0,
            "realized_pnl": _round2(rep["realized"]),
            "unrealized_pnl": _round2(unrealized_total),
            "max_drawdown_pct": _round2(max_dd * 100),
            "days": len(curve),
        }
        if len(curve) >= 2 and curve[0]["equity"] > 0:
            first_eq = initial
            last_eq = curve[-1]["equity"]
            days = len(curve)
            if last_eq > 0:
                metrics["annualized_return_pct"] = _round2(((last_eq / first_eq) ** (252.0 / days) - 1) * 100 if days > 1 else 0.0)
            else:
                metrics["annualized_return_pct"] = -100.0
            bench_pts = [p for p in curve if p.get("benchmark") is not None]
            if len(bench_pts) >= 2 and bench_pts[0]["benchmark"]:
                metrics["benchmark_return_pct"] = _round2((bench_pts[-1]["benchmark"] / bench_pts[0]["benchmark"] - 1) * 100)
            else:
                metrics["benchmark_return_pct"] = None
        else:
            metrics["annualized_return_pct"] = 0.0
            metrics["benchmark_return_pct"] = None
        return {
            "account": {
                "id": acc["id"], "name": acc["name"], "initial_cash": initial,
                "cash": cash, "market_value": _round2(market_value), "total_asset": total_asset,
                "total_return_pct": metrics["total_return_pct"], "realized_pnl": metrics["realized_pnl"],
                "created_at": acc["created_at"],
            },
            "positions": positions, "orders": orders_out, "equity": curve, "metrics": metrics,
        }


def apply_signal(account_id: int, code: str, ratio: float = 0.2, trade_date: Optional[str] = None) -> dict:
    """按最新决策卡的 final_action 执行模拟交易。"""
    code = normalize_code(code)
    try:
        ratio = float(ratio)
    except Exception:
        raise PaperError("ratio 必须是数字")
    ratio = max(0.01, min(1.0, ratio))
    with db_conn() as conn:
        card = conn.execute(
            "SELECT * FROM decision_card WHERE code=? ORDER BY trade_date DESC, id DESC LIMIT 1", (code,)
        ).fetchone()
        if card is None:
            raise PaperError(f"{code} 还没有决策卡，请先执行分析")
        action = card["final_action"] or "观望"
        acc = _get_account(conn, account_id)
        orders = _load_orders(conn, account_id)
        rep = _replay(acc["initial_cash"], orders)
        if action in ("买入", "增持"):
            if trade_date:
                q = conn.execute("SELECT close, trade_date FROM daily_quote WHERE code=? AND trade_date=?",
                                 (code, trade_date)).fetchone()
            else:
                q = conn.execute(
                    "SELECT close, trade_date FROM daily_quote WHERE code=? ORDER BY trade_date DESC LIMIT 1", (code,)
                ).fetchone()
            if q is None or q["close"] is None:
                raise PaperError(f"{code} 没有可用行情，无法模拟买入")
            price = float(q["close"])
            budget = rep["cash"] * ratio
            qty = int(budget // (price * 100.0)) * 100
            if qty <= 0:
                raise PaperError(
                    f"可用资金 {rep['cash']:.2f} 不足以按 {int(ratio*100)}% 仓位买入一手（100 股约需 {price*100:.2f} 元）"
                )
            side, note = "BUY", f"按决策卡建议「{action}」模拟买入（预算比例 {int(ratio*100)}%）"
        elif action in ("卖出", "减持"):
            pos = rep["positions"].get(code)
            if pos is None:
                raise PaperError("当前没有该股票持仓，无法按信号卖出")
            sellable = pos["sellable"]
            if sellable <= 0:
                raise PaperError("T+1 限制：当前持仓均为当日买入，暂无可卖数量")
            if action == "卖出":
                qty = sellable
            else:
                qty = max(100, (sellable // 2 // 100) * 100)
                qty = min(qty, sellable)
            side, note = "SELL", f"按决策卡建议「{action}」模拟卖出（可卖 {sellable} 股）"
        else:
            return {"card_action": action, "card_direction": card["direction"],
                    "order": None, "message": f"最新建议为「{action}」，不产生交易。"}
    order = place_order(account_id, code, side, qty, trade_date=trade_date, note=note, source="signal")
    return {"card_action": action, "card_direction": card["direction"], "order": order,
            "message": f"已按决策卡建议「{action}」模拟 {side} {qty} 股"}
