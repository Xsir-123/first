# -*- coding: utf-8 -*-
"""数据源适配层：akshare（主）/ baostock（备）。

对外只暴露本文件内的函数，业务层不直接关心数据源。
注意：akshare 1.20.82 对 1.20.46 的部分接口做了改名（stock_zh_a_hist_em 等），
这里同时保留新名与旧名回退，避免后续版本变动时直接失效。
"""
from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import logging
import re
from typing import Optional

import httpx
import pandas as pd

from .config import BENCHMARK_CODE, BENCHMARK_NAME
from .db import db_conn, log_fetch, now_str

logger = logging.getLogger(__name__)

QUOTE_COLS = [
    "open", "high", "low", "close", "pre_close", "volume", "amount",
    "pct_chg", "turnover_rate", "adj_factor",
]
NUM_COLS = QUOTE_COLS + ["open", "high", "low", "close"]


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def normalize_code(raw: str) -> str:
    """把用户输入规范成 6 位股票代码。如 'sh600519' / '600519.SH' -> '600519'。"""
    if raw is None:
        raise ValueError("股票代码为空")
    s = str(raw).strip().upper()
    m = re.search(r"(\d{6})", s)
    if not m:
        raise ValueError(f"无法识别的股票代码: {raw}")
    code = m.group(1)
    if code == "000300" and ("SH" in s or "SH" in s):
        # 沪深300 指数是特殊代码，不允许当作个股
        raise ValueError("000300.SH 是沪深300指数；这里请输入个股代码")
    return code


def market_prefix(code: str) -> str:
    code = normalize_code(code)
    if code.startswith(("6", "9", "5")):
        return "sh"
    if code.startswith(("0", "2", "3", "1")):
        return "sz"
    if code.startswith(("4", "8", "920")):
        return "bj"
    return "sh"


def _exchange_name(code: str) -> str:
    p = market_prefix(code)
    return {"sh": "SH", "sz": "SZ", "bj": "BJ"}.get(p, "SH")


def _to_float(v):
    if v is None:
        return None
    if isinstance(v, float) and pd.isna(v):
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-", "--", "None", "nan", "NaN"):
        return None
    try:
        return float(s)
    except Exception:
        return None


def _norm_date(v) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    s = s[:10].replace("/", "-")
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return None


def _empty_quotes() -> pd.DataFrame:
    return pd.DataFrame(columns=["trade_date"] + QUOTE_COLS)


def _finalize_quotes(df: pd.DataFrame) -> pd.DataFrame:
    """统一列、类型、排序、pre_close 补全。"""
    if df is None or len(df) == 0:
        return _empty_quotes()
    df = df.copy()
    df["trade_date"] = df["trade_date"].map(_norm_date)
    df = df[df["trade_date"].notna()].copy()
    # 去重（保留最后一条）
    df = df.drop_duplicates(subset=["trade_date"], keep="last")
    for c in QUOTE_COLS:
        if c not in df.columns:
            df[c] = None
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.sort_values("trade_date").reset_index(drop=True)
    # pre_close 优先用原始值；缺失时用前一日 close 或由涨跌幅倒推
    if df["pre_close"].isna().any():
        fallback = df["close"].shift(1)
        # 用 pct_chg 倒推（当 close 与 pct 有效）
        with_pct = df["close"] / (1 + df["pct_chg"] / 100.0)
        with_pct = with_pct.where(df["pct_chg"].notna() & (df["pct_chg"] > -100))
        df["pre_close"] = df["pre_close"].fillna(fallback).fillna(with_pct)
    if df["pct_chg"].isna().all():
        df["pct_chg"] = (df["close"].pct_change() * 100).round(4)
    if df["adj_factor"].isna().any() or (df["adj_factor"] == 0).any():
        df["adj_factor"] = df["adj_factor"].where(df["adj_factor"].notna() & (df["adj_factor"] != 0), 1.0)
    df["adj_factor"] = df["adj_factor"].fillna(1.0)
    return df[["trade_date"] + QUOTE_COLS]


# ---------------------------------------------------------------------------
# akshare 源
# ---------------------------------------------------------------------------

def _ak():
    import akshare as ak  # 延迟导入，缩短无网络时启动时间
    return ak


def _ak_chinese_cols(df: pd.DataFrame) -> pd.DataFrame:
    ren = {}
    mapping = {
        "日期": "trade_date", "开盘": "open", "收盘": "close", "最高": "high", "最低": "low",
        "成交量": "volume", "成交额": "amount", "涨跌幅": "pct_chg", "换手率": "turnover_rate",
        "涨跌额": "change",
    }
    for zh, en in mapping.items():
        if zh in df.columns:
            ren[zh] = en
    return df.rename(columns=ren)


def fetch_daily_akshare(code: str, start: date, end: date) -> pd.DataFrame:
    code = normalize_code(code)
    ak = _ak()
    fn = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有 stock_zh_a_hist_em 接口")
    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    raw = fn(symbol=code, period="daily", start_date=s, end_date=e, adjust="")
    if raw is None or len(raw) == 0:
        raise RuntimeError("akshare 返回空日线")
    df = _ak_chinese_cols(raw)
    df = df.rename(columns={"volume": "volume_lots"})
    df["trade_date"] = df["trade_date"].map(_norm_date)
    df["volume"] = pd.to_numeric(df.get("volume_lots"), errors="coerce") * 100.0  # 手 -> 股
    df["adj_factor"] = 1.0
    # 前复权因子：qfq_close / raw_close（用于指标计算，不改变原始行情）
    try:
        qraw = fn(symbol=code, period="daily", start_date=s, end_date=e, adjust="qfq")
        if qraw is not None and len(qraw):
            q = _ak_chinese_cols(qraw)[["trade_date", "close"]].copy()
            q["trade_date"] = q["trade_date"].map(_norm_date)
            q["qfq_close"] = pd.to_numeric(q["close"], errors="coerce")
            df = df.merge(q[["trade_date", "qfq_close"]], on="trade_date", how="left")
            with pd.option_context("mode.use_inf_as_na", True) if False else _NullCtx():
                factor = df["qfq_close"] / pd.to_numeric(df["close"], errors="coerce")
                df["adj_factor"] = factor.where(factor.notna() & (factor > 0), 1.0)
    except Exception as exc:  # qfq 失败不致命
        logger.warning("获取前复权因子失败 %s: %s", code, exc)
        df["adj_factor"] = 1.0
    if "pre_close" not in df.columns:
        if "change" in df.columns:
            df["pre_close"] = pd.to_numeric(df["close"], errors="coerce") - pd.to_numeric(df["change"], errors="coerce")
        else:
            df["pre_close"] = None
    return _finalize_quotes(df)


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fetch_daily_baostock(code: str, start: date, end: date) -> pd.DataFrame:
    code = normalize_code(code)
    import baostock as bs
    lg = bs.login()
    try:
        if str(getattr(lg, "error_code", "0")) != "0":
            raise RuntimeError(f"baostock 登录失败: {getattr(lg, 'error_msg', '')}")
        bscode = f"{market_prefix(code)}.{code}"
        fields = "date,open,high,low,close,preclose,volume,amount,turn,pctChg"
        rs = bs.query_history_k_data_plus(
            bscode, fields, start_date=start.isoformat(), end_date=end.isoformat(),
            frequency="d", adjustflag="3",
        )
        if str(rs.error_code) != "0":
            raise RuntimeError(f"baostock 查询失败: {rs.error_msg}")
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            raise RuntimeError("baostock 返回空日线")
        df = pd.DataFrame(rows, columns=fields.split(","))
        df = df.rename(columns={
            "date": "trade_date", "preclose": "pre_close", "turn": "turnover_rate", "pctChg": "pct_chg",
        })
        df["adj_factor"] = 1.0
        return _finalize_quotes(df)
    finally:
        try:
            bs.logout()
        except Exception:
            pass


def fetch_index_akshare(code: str, start: date, end: date) -> pd.DataFrame:
    ak = _ak()
    s, e = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
    df = None
    errors = []
    fn = getattr(ak, "index_zh_hist_em", None)
    if fn is not None:
        try:
            raw = fn(symbol=code, period="daily", start_date=s, end_date=e)
            df = _ak_chinese_cols(raw)
        except Exception as exc:
            errors.append(f"index_zh_hist_em:{exc}")
    if df is None or len(df) == 0:
        fn2 = getattr(ak, "index_zh_daily_sina", None)
        if fn2 is None:
            raise RuntimeError("; ".join(errors) or "无可用指数接口")
        raw = fn2(symbol=("sh" + code if not code.startswith("sh") else code))
        raw = raw.rename(columns={"date": "trade_date"})
        raw = raw[["trade_date", "open", "high", "low", "close", "volume"]].copy()
        raw["trade_date"] = raw["trade_date"].astype(str).map(_norm_date)
        raw = raw[(raw["trade_date"] >= start.isoformat()) & (raw["trade_date"] <= end.isoformat())]
        raw["amount"] = None
        raw["turnover_rate"] = None
        raw["adj_factor"] = 1.0
        raw["pre_close"] = None
        return _finalize_quotes(raw)
    if "trade_date" not in df.columns:
        raise RuntimeError("指数返回列无法识别")
    df["trade_date"] = df["trade_date"].map(_norm_date)
    df["adj_factor"] = 1.0
    if "pre_close" not in df.columns:
        df["pre_close"] = None
    return _finalize_quotes(df)


def fetch_index_baostock(code: str, start: date, end: date) -> pd.DataFrame:
    import baostock as bs
    lg = bs.login()
    try:
        if str(getattr(lg, "error_code", "0")) != "0":
            raise RuntimeError(f"baostock 登录失败: {getattr(lg, 'error_msg', '')}")
        bscode = f"sh.{code}" if not code.startswith(("sz", "sh")) else code
        fields = "date,open,high,low,close,preclose,volume,amount,pctChg"
        rs = bs.query_history_k_data_plus(
            bscode, fields, start_date=start.isoformat(), end_date=end.isoformat(),
            frequency="d", adjustflag="3",
        )
        if str(rs.error_code) != "0":
            raise RuntimeError(f"baostock 查询失败: {rs.error_msg}")
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        if not rows:
            raise RuntimeError("baostock 返回空指数")
        df = pd.DataFrame(rows, columns=fields.split(","))
        df = df.rename(columns={"date": "trade_date", "preclose": "pre_close", "pctChg": "pct_chg"})
        df["turnover_rate"] = None
        df["adj_factor"] = 1.0
        return _finalize_quotes(df)
    finally:
        try:
            bs.logout()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 基础信息 / 交易日历 / 估值
# ---------------------------------------------------------------------------

def fetch_stock_basic(code: str) -> dict:
    """股票名称/行业/上市日：akshare 主，baostock 备（akshare 个别站点 SSL 不通时仍能拿到）。"""
    code = normalize_code(code)
    info = {"code": code, "name": code, "exchange": _exchange_name(code),
            "industry": "", "list_date": "", "is_st": 0}
    # 1) akshare 东财个股信息
    try:
        ak = _ak()
        fn = getattr(ak, "stock_individual_info_em", None)
        if fn is not None:
            df = fn(symbol=code)
            if df is not None and len(df) and {"item", "value"}.issubset(set(df.columns)):
                items = {str(r["item"]).strip(): str(r["value"]).strip() for _, r in df.iterrows()}
                nm = items.get("股票简称") or items.get("简称") or ""
                if nm:
                    info["name"] = nm
                info["industry"] = items.get("行业", "") or ""
                info["list_date"] = _norm_date(items.get("上市时间", "")) or ""
    except Exception as exc:
        logger.warning("akshare 基础信息失败 %s: %s", code, exc)
    # 2) baostock 补充（名称 / 上市日 / 行业）
    if info["name"] == code or not info["list_date"] or not info["industry"]:
        try:
            import baostock as bs
            lg = bs.login()
            try:
                if str(getattr(lg, "error_code", "0")) == "0":
                    bscode = f"{market_prefix(code)}.{code}"
                    rs = bs.query_stock_basic(code=bscode)
                    rows = []
                    while str(rs.error_code) == "0" and rs.next():
                        rows.append(rs.get_row_data())
                    if rows and len(rows[0]) >= 6:
                        _, nm, ipo, _out, _typ, _status = rows[0][:6]
                        if nm:
                            info["name"] = nm
                        if ipo:
                            info["list_date"] = _norm_date(ipo) or info["list_date"]
                    if not info["industry"]:
                        rs2 = bs.query_stock_industry(code=bscode)
                        rows2 = []
                        while str(rs2.error_code) == "0" and rs2.next():
                            rows2.append(rs2.get_row_data())
                        if rows2 and len(rows2[0]) >= 4:
                            info["industry"] = rows2[0][3] or ""
            finally:
                try:
                    bs.logout()
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("baostock 基础信息失败 %s: %s", code, exc)
    info["is_st"] = 1 if "ST" in info["name"].upper() else 0
    return info


def ensure_basic(code: str) -> dict:
    code = normalize_code(code)
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM stock_basic WHERE code=?", (code,)).fetchone()
    if row is not None and row["name"] and row["name"] != code:
        return dict(row)
    info = fetch_stock_basic(code)
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO stock_basic(code,name,exchange,industry,list_date,is_st,updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET name=excluded.name, exchange=excluded.exchange, industry=excluded.industry, "
            "list_date=excluded.list_date, is_st=excluded.is_st, updated_at=excluded.updated_at",
            (code, info["name"], info["exchange"], info["industry"], info["list_date"], info["is_st"], now_str()),
        )
    return info


def fetch_trade_calendar(start: date, end: date) -> list[str]:
    """返回 [start, end] 内所有日期字符串；交易日为 '1'。"""
    ak = _ak()
    fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(ak, "tool_trade_date_hist_sina", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有交易日历接口")
    df = fn()
    col = "trade_date" if "trade_date" in df.columns else df.columns[0]
    open_days = set(pd.to_datetime(df[col]).dt.strftime("%Y-%m-%d"))
    all_days = []
    cur = start
    while cur <= end:
        all_days.append((cur.isoformat(), 1 if cur.isoformat() in open_days else 0))
        cur += dt.timedelta(days=1)
    return all_days


def sync_calendar(start: date, end: date) -> int:
    started = now_str()
    try:
        days = fetch_trade_calendar(start, end)
        with db_conn() as conn:
            conn.executemany(
                "INSERT INTO trade_calendar(date,is_open) VALUES(?,?) "
                "ON CONFLICT(date) DO UPDATE SET is_open=excluded.is_open", days,
            )
        log_fetch("sync_calendar", "", end.isoformat(), "ok", len(days), "", started)
        return len(days)
    except Exception as exc:
        # 网络失败时保留已有日历；不写入错误数据
        log_fetch("sync_calendar", "", end.isoformat(), "error", 0, str(exc), started)
        logger.warning("同步交易日历失败: %s", exc)
        return 0


def is_trading_day(d: Optional[date] = None) -> bool:
    d = d or dt.date.today()
    with db_conn() as conn:
        row = conn.execute("SELECT is_open FROM trade_calendar WHERE date=?", (d.isoformat(),)).fetchone()
    if row is not None:
        return bool(row["is_open"])
    return d.weekday() < 5  # 没有日历时退化为工作日判断


def fetch_valuation_akshare(code: str, start: date, end: date) -> list[dict]:
    """通过百度估值接口取近一年 PE(TTM) 与 PB 历史（akshare 1.20.82 可用）。"""
    code = normalize_code(code)
    ak = _ak()
    fn = getattr(ak, "stock_zh_valuation_baidu", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有 stock_zh_valuation_baidu 接口")
    series = {}
    for indicator, key in (("市盈率(TTM)", "pe_ttm"), ("市净率", "pb")):
        try:
            df = fn(symbol=code, indicator=indicator, period="近一年")
            if df is not None and len(df):
                dcol = "date" if "date" in df.columns else df.columns[0]
                vcol = "value" if "value" in df.columns else df.columns[1]
                for _, r in df.iterrows():
                    d = _norm_date(r[dcol])
                    v = _to_float(r[vcol])
                    if d and v is not None and start.isoformat() <= d <= end.isoformat():
                        series.setdefault(d, {})[key] = v
        except Exception as exc:
            logger.warning("获取估值 %s %s 失败: %s", code, indicator, exc)
    return [{"trade_date": d, "pe_ttm": v.get("pe_ttm"), "pb": v.get("pb")} for d, v in sorted(series.items())]


def sync_valuation(code: str, start: date, end: date) -> int:
    started = now_str()
    try:
        rows = fetch_valuation_akshare(code, start, end)
        if rows:
            with db_conn() as conn:
                conn.executemany(
                    "INSERT INTO valuation_daily(code,trade_date,pe_ttm,pb) VALUES(?,?,?,?) "
                    "ON CONFLICT(code,trade_date) DO UPDATE SET pe_ttm=COALESCE(excluded.pe_ttm, valuation_daily.pe_ttm), "
                    "pb=COALESCE(excluded.pb, valuation_daily.pb)",
                    [(code, r["trade_date"], r["pe_ttm"], r["pb"]) for r in rows],
                )
        log_fetch("sync_valuation", code, end.isoformat(), "ok", len(rows), "", started)
        return len(rows)
    except Exception as exc:
        log_fetch("sync_valuation", code, end.isoformat(), "error", 0, str(exc), started)
        logger.warning("同步估值失败 %s: %s", code, exc)
        return 0


def valuation_features(code: str, end_date: Optional[str] = None) -> Optional[dict]:
    with db_conn() as conn:
        if end_date:
            rows = conn.execute(
                "SELECT * FROM valuation_daily WHERE code=? AND trade_date<=? ORDER BY trade_date", (code, end_date)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM valuation_daily WHERE code=? ORDER BY trade_date", (code,)).fetchall()
    if not rows:
        return None
    latest = rows[-1]
    pe = latest["pe_ttm"]
    pb = latest["pb"]

    def _pct(col, val):
        if val is None or val <= 0:
            return None
        vals = [r[col] for r in rows if r[col] is not None and r[col] > 0]
        if len(vals) < 20:
            return None
        return round(sum(1 for x in vals if x <= val) / len(vals) * 100.0, 1)

    # 如果最新一天只有 pb 没有 pe，向前找最近的 pe
    if pe is None:
        for r in reversed(rows):
            if r["pe_ttm"] is not None:
                pe = r["pe_ttm"]
                break
    if pb is None:
        for r in reversed(rows):
            if r["pb"] is not None:
                pb = r["pb"]
                break
    pe_hist = [r["pe_ttm"] for r in rows if r["pe_ttm"] is not None]
    pb_hist = [r["pb"] for r in rows if r["pb"] is not None]
    def _pct_list(vals, v):
        if v is None or v <= 0:
            return None
        pos = [x for x in vals if x is not None and x > 0]
        if len(pos) < 20:
            return None
        return round(sum(1 for x in pos if x <= v) / len(pos) * 100.0, 1)
    return {
        "trade_date": latest["trade_date"], "pe_ttm": pe, "pb": pb,
        "pe_percentile": _pct_list(pe_hist, pe), "pb_percentile": _pct_list(pb_hist, pb),
        "points": len(rows),
    }


# ---------------------------------------------------------------------------
# 同步 / 回填
# ---------------------------------------------------------------------------

def _upsert_quotes(conn, code: str, df: pd.DataFrame) -> int:
    rows = []
    for _, r in df.iterrows():
        rows.append((code, r["trade_date"], _to_float(r["open"]), _to_float(r["high"]), _to_float(r["low"]),
                     _to_float(r["close"]), _to_float(r["pre_close"]), _to_float(r["volume"]),
                     _to_float(r["amount"]), _to_float(r["pct_chg"]), _to_float(r["turnover_rate"]),
                     _to_float(r["adj_factor"]) if _to_float(r["adj_factor"]) is not None else 1.0))
    conn.executemany(
        "INSERT INTO daily_quote(code,trade_date,open,high,low,close,pre_close,volume,amount,pct_chg,turnover_rate,adj_factor) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code,trade_date) DO UPDATE SET "
        "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, pre_close=excluded.pre_close, "
        "volume=excluded.volume, amount=excluded.amount, pct_chg=excluded.pct_chg, turnover_rate=excluded.turnover_rate, "
        "adj_factor=excluded.adj_factor", rows,
    )
    return len(rows)


def sync_stock(code: str, start: date, end: date) -> dict:
    code = normalize_code(code)
    started = now_str()
    errors = []
    df = None
    source = None
    for name, fn in (("akshare", fetch_daily_akshare), ("baostock", fetch_daily_baostock)):
        try:
            df = fn(code, start, end)
            if df is not None and len(df):
                source = name
                break
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            logger.warning("fetch %s from %s failed: %s", code, name, exc)
    if df is None or len(df) == 0:
        msg = "; ".join(errors) or "没有数据"
        log_fetch("sync_stock", code, end.isoformat(), "error", 0, msg, started)
        raise RuntimeError(f"获取 {code} 日线失败：{msg}")
    with db_conn() as conn:
        n = _upsert_quotes(conn, code, df)
    log_fetch("sync_stock", code, end.isoformat(), "ok", n, f"source={source}", started)
    try:
        ensure_basic(code)
    except Exception:
        pass
    return {"code": code, "rows": n, "source": source}


def sync_index(start: date, end: date) -> dict:
    started = now_str()
    errors = []
    df = None
    source = None
    for name, fn in (("akshare", fetch_index_akshare), ("baostock", fetch_index_baostock)):
        try:
            df = fn("000300", start, end)
            if df is not None and len(df):
                source = name
                break
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            logger.warning("fetch index from %s failed: %s", name, exc)
    if df is None or len(df) == 0:
        msg = "; ".join(errors) or "没有数据"
        log_fetch("sync_index", BENCHMARK_CODE, end.isoformat(), "error", 0, msg, started)
        raise RuntimeError(f"获取沪深300指数失败：{msg}")
    with db_conn() as conn:
        n = _upsert_quotes(conn, BENCHMARK_CODE, df)
        conn.execute(
            "INSERT INTO stock_basic(code,name,exchange,industry,list_date,is_st,updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(code) DO UPDATE SET name=excluded.name, exchange='INDEX', updated_at=excluded.updated_at",
            (BENCHMARK_CODE, BENCHMARK_NAME, "INDEX", "指数", "", 0, now_str()),
        )
    log_fetch("sync_index", BENCHMARK_CODE, end.isoformat(), "ok", n, f"source={source}", started)
    return {"code": BENCHMARK_CODE, "rows": n, "source": source}


def latest_quote_date(code: str) -> Optional[str]:
    with db_conn() as conn:
        r = conn.execute("SELECT MAX(trade_date) AS d FROM daily_quote WHERE code=?", (code,)).fetchone()
    return r["d"] if r and r["d"] else None


def backfill(codes: Optional[list[str]] = None, years: int = 2) -> dict:
    """回填自选股（或指定 codes）历史日线 + 指数 + 交易日历 + 估值。"""
    if codes:
        norm = []
        for c in codes:
            try:
                nc = normalize_code(c)
                if nc not in norm:
                    norm.append(nc)
            except Exception as exc:
                logger.warning("跳过无效代码 %s: %s", c, exc)
        codes = norm
    else:
        with db_conn() as conn:
            codes = [r["code"] for r in conn.execute("SELECT code FROM watchlist ORDER BY code").fetchall()]
    if not codes:
        raise ValueError("自选列表为空，请先添加自选股或传入 --codes")
    today = dt.date.today()
    start = today - dt.timedelta(days=365 * years + 30)
    end = today
    results = []
    with db_conn() as conn:
        for code in codes:
            conn.execute("INSERT OR IGNORE INTO watchlist(code,note,created_at) VALUES(?,?,?)",
                         (code, "", now_str()))
    for code in codes:
        item = {"code": code, "ok": False, "rows": 0, "source": "", "error": ""}
        try:
            ensure_basic(code)
            r = sync_stock(code, start, end)
            item.update(ok=True, rows=r["rows"], source=r["source"])
            try:
                sync_valuation(code, start, end)
            except Exception:
                pass
            try:
                sync_knowledge(code, announcement_days=365)
            except Exception:
                pass
        except Exception as exc:
            item["error"] = str(exc)
        results.append(item)
    idx_ok = True
    idx_err = ""
    try:
        sync_index(start, end)
    except Exception as exc:
        idx_ok = False
        idx_err = str(exc)
    cal = sync_calendar(start, min(end + dt.timedelta(days=45), dt.date(today.year + 1, 12, 31)))
    return {"ok": any(x["ok"] for x in results), "codes": results, "index_ok": idx_ok,
            "index_error": idx_err, "calendar_rows": cal, "range": [start.isoformat(), end.isoformat()]}


# ---------------------------------------------------------------------------
# 股票知识库：公司资料 / 财务摘要 / 公告 / 新闻 / 资金流
# ---------------------------------------------------------------------------

DEMO_PREFIX = "演示"


def _clean_text(v) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except Exception:
        pass
    s = html_lib.unescape(str(v))
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _num_val(v) -> Optional[float]:
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    if isinstance(v, (int, float)):
        f = float(v)
        return None if (f != f or f in (float("inf"), float("-inf"))) else f
    s = str(v).strip().replace(",", "").replace("%", "")
    mult = 1.0
    if s.endswith("亿"):
        s = s[:-1]; mult = 1e8
    elif s.endswith("万"):
        s = s[:-1]; mult = 1e4
    try:
        return float(s) * mult
    except Exception:
        return None


def is_demo_stock(code: str) -> bool:
    try:
        with db_conn() as conn:
            r = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
        return bool(r and str(r["name"]).startswith(DEMO_PREFIX))
    except Exception:
        return False


FIN_METRICS = {
    "revenue": ["营业总收入"],
    "net_profit": ["归母净利润"],
    "deducted_profit": ["扣非净利润"],
    "roe": ["净资产收益率(ROE)"],
    "gross_margin": ["毛利率"],
    "net_margin": ["销售净利率"],
    "debt_ratio": ["资产负债率"],
    "ocf": ["经营现金流量净额"],
    "eps": ["基本每股收益"],
    "revenue_yoy": ["营业总收入增长率"],
    "net_profit_yoy": ["归属母公司净利润增长率"],
    "current_ratio": ["流动比率"],
    "quick_ratio": ["速动比率"],
}


def fetch_financial_abstract(code: str) -> list[dict]:
    """新浪/akshare 财务摘要：宽表（指标 x 报告期）。返回最近 12 期关键指标。"""
    code = normalize_code(code)
    ak = _ak()
    fn = getattr(ak, "stock_financial_abstract", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有 stock_financial_abstract 接口")
    df = fn(symbol=code)
    if df is None or len(df) == 0 or "指标" not in df.columns:
        raise RuntimeError("财务摘要返回为空或格式异常")
    period_cols = sorted([c for c in df.columns if re.fullmatch(r"\d{8}", str(c))], reverse=True)[:12]
    if not period_cols:
        raise RuntimeError("财务摘要没有报告期列")
    rows = []
    for pc in period_cols:
        rd = _norm_date(str(pc))
        if not rd:
            continue
        rec = {"report_date": rd}
        for key, names in FIN_METRICS.items():
            val = None
            for nm in names:
                sub = df[df["指标"].astype(str).str.strip() == nm]
                for _, rr in sub.iterrows():
                    val = _num_val(rr.get(pc))
                    if val is not None:
                        break
                if val is not None:
                    break
            rec[key] = val
        rows.append(rec)
    if not rows:
        raise RuntimeError("财务摘要没有可用数据")
    return sorted(rows, key=lambda x: x["report_date"])


def fetch_profile_cninfo(code: str) -> dict:
    code = normalize_code(code)
    ak = _ak()
    fn = getattr(ak, "stock_profile_cninfo", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有 stock_profile_cninfo 接口")
    df = fn(symbol=code)
    if df is None or len(df) == 0:
        raise RuntimeError("公司资料返回为空")
    row = df.iloc[0]
    def g(*keys):
        for k in keys:
            if k in df.columns:
                s = _clean_text(row.get(k))
                if s:
                    return s
        return ""
    rec = {
        "code": code,
        "name": g("A股简称", "公司名称"),
        "full_name": g("公司名称"),
        "industry": g("所属行业"),
        "main_business": g("主营业务"),
        "business_scope": g("经营范围"),
        "intro": g("机构简介"),
        "website": g("官方网站"),
        "region": g("注册地址", "办公地址"),
        "listing_date": _norm_date(g("上市日期")) or g("上市日期"),
    }
    return rec


def fetch_announcements_cninfo(code: str, start: date, end: date) -> list[dict]:
    """巨潮资讯公告：按公告时间倒序。"""
    code = normalize_code(code)
    ak = _ak()
    fn = getattr(ak, "stock_zh_a_disclosure_report_cninfo", None)
    if fn is None:
        raise RuntimeError("当前 akshare 没有公告接口")
    df = fn(symbol=code, market="沪深京", keyword="", category="",
            start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    if df is None or len(df) == 0:
        return []
    out = []
    for _, r in df.iterrows():
        title = _clean_text(r.get("公告标题"))
        pub = _clean_text(r.get("公告时间"))
        url = _clean_text(r.get("公告链接"))
        if not title or not pub:
            continue
        out.append({"publish_time": pub[:19], "title": title[:300], "url": url})
    # 去重（同一秒同标题）
    seen = set(); uniq = []
    for x in sorted(out, key=lambda x: x["publish_time"], reverse=True):
        k = (x["publish_time"], x["title"])
        if k in seen:
            continue
        seen.add(k); uniq.append(x)
    return uniq[:150]


def fetch_news_em_direct(code: str, page_size: int = 30) -> list[dict]:
    """东方财富个股新闻（直接 HTTP，绕开 akshare 的 certifi/curl 证书问题）。"""
    code = normalize_code(code)
    inner = {
        "uid": "", "keyword": code, "type": ["cmsArticleWebOld"], "client": "web",
        "clientType": "web", "clientVersion": "curr",
        "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "time", "pageIndex": 1,
                                        "pageSize": int(page_size), "preTag": "", "postTag": ""}},
    }
    params = {"cb": "jQuery123", "param": json.dumps(inner, ensure_ascii=False), "_": "1797680000000"}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36",
        "Referer": "https://so.eastmoney.com/news/s?keyword=" + code, "Accept": "*/*",
    }
    r = httpx.get("https://search-api-web.eastmoney.com/search/jsonp", params=params, headers=headers, timeout=20.0)
    r.raise_for_status()
    t = r.text.strip()
    if "(" in t and t.endswith(")"):
        j = json.loads(t[t.index("(") + 1: t.rindex(")")])
    else:
        j = json.loads(t)
    items = (j.get("result") or {}).get("cmsArticleWebOld") or []
    out = []
    for it in items:
        title = _clean_text(it.get("title"))
        content = _clean_text(it.get("content"))
        date = _clean_text(it.get("date"))
        media = _clean_text(it.get("mediaName"))
        acode = _clean_text(it.get("code"))
        if not title:
            continue
        url = f"https://finance.eastmoney.com/a/{acode}.html" if acode else ""
        out.append({"published_at": date[:19], "title": title[:200], "source": media[:50],
                    "url": url, "summary": content[:500]})
    return out[:page_size]


def _moneyflow_from_points(points: list[str]) -> dict:
    """东财 fflow klines 每行字段: 日期,主力净额,小单净额,中单净额,大单净额,超大单净额,
    主力净占比,小单净占比,中单净占比,大单净占比,超大单净占比,收盘价,涨跌幅,-,-"""
    d = _norm_date(points[0]) if len(points) > 0 else None
    if not d:
        return {}
    def at(i):
        return _num_val(points[i]) if len(points) > i else None
    return {
        "trade_date": d, "close": at(11), "pct_chg": at(12),
        "main_net": at(1), "main_net_pct": at(6),
        "small_net": at(2), "small_pct": at(7),
        "medium_net": at(3), "medium_pct": at(8),
        "large_net": at(4), "large_pct": at(9),
        "super_large_net": at(5), "super_large_pct": at(10),
    }


def fetch_moneyflow_em(code: str) -> list[dict]:
    """东方财富个股资金流（近 120 个交易日）。httpx 直连优先，失败再用 akshare。"""
    code = normalize_code(code)
    market = "bj" if market_prefix(code) == "bj" else ("sh" if market_prefix(code) == "sh" else "sz")
    market_map = {"sh": 1, "sz": 0, "bj": 0}
    out = []
    direct_err = None
    try:
        params = {
            "lmt": "0", "klt": "101", "secid": f"{market_map[market]}.{code}",
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            "ut": "b2884a393a59ad64002292a3e90d46a5", "_": str(int(__import__("time").time() * 1000)),
        }
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36",
                   "Referer": "https://data.eastmoney.com/zjlx/detail.html"}
        r = httpx.get("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get",
                      params=params, headers=headers, timeout=20.0)
        r.raise_for_status()
        klines = ((r.json() or {}).get("data") or {}).get("klines") or []
        for line in klines:
            rec = _moneyflow_from_points(str(line).split(","))
            if rec:
                out.append(rec)
    except Exception as exc:
        direct_err = exc
    akshare_err = None
    if not out:
        try:
            ak = _ak()
            fn = getattr(ak, "stock_fund_flow_individual_hist_em", None)
            if fn is None:
                raise RuntimeError("当前 akshare 没有资金流接口")
            try:
                df = fn(symbol=code, market=market)
            except TypeError:
                df = fn(symbol=code)
            if df is None or len(df) == 0:
                raise RuntimeError("资金流返回为空")
            cmap = {
                "日期": "trade_date", "收盘价": "close", "涨跌幅": "pct_chg",
                "主力净流入-净额": "main_net", "主力净流入-净占比": "main_net_pct",
                "超大单净流入-净额": "super_large_net", "超大单净流入-净占比": "super_large_pct",
                "大单净流入-净额": "large_net", "大单净流入-净占比": "large_pct",
                "中单净流入-净额": "medium_net", "中单净流入-净占比": "medium_pct",
                "小单净流入-净额": "small_net", "小单净流入-净占比": "small_pct",
            }
            df = df.rename(columns={k: v for k, v in cmap.items() if k in df.columns})
            if "trade_date" not in df.columns:
                raise RuntimeError("资金流列无法识别")
            for _, r in df.iterrows():
                d = _norm_date(r.get("trade_date"))
                if not d:
                    continue
                rec = {"trade_date": d}
                for k in ("close", "pct_chg", "main_net", "main_net_pct", "super_large_net", "super_large_pct",
                          "large_net", "large_pct", "medium_net", "medium_pct", "small_net", "small_pct"):
                    rec[k] = _num_val(r.get(k))
                out.append(rec)
        except Exception as exc:
            akshare_err = exc
    if not out:
        # 兜底：新浪个股资金流历史（r0_net 口径），返回近 120 个交易日
        try:
            prefix = market_prefix(code)
            r = httpx.get(
                "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_zjlrqs",
                params={"daima": f"{prefix}{code}"},
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36",
                         "Referer": "https://finance.sina.com.cn/"}, timeout=20.0)
            r.raise_for_status()
            arr = r.json()
            for x in (arr or [])[:120]:
                d = _norm_date(x.get("opendate"))
                if not d:
                    continue
                chg = _num_val(x.get("changeratio"))
                pct = _num_val(x.get("r0_ratio"))
                out.append({
                    "trade_date": d, "close": _num_val(x.get("trade")),
                    "pct_chg": (chg * 100.0) if chg is not None else None,
                    "main_net": _num_val(x.get("r0_net")), "main_net_pct": (pct * 100.0) if pct is not None else None,
                    "super_large_net": None, "super_large_pct": None,
                    "large_net": None, "large_pct": None,
                    "medium_net": None, "medium_pct": None,
                    "small_net": None, "small_pct": None,
                })
        except Exception as exc:
            raise RuntimeError(f"资金流获取失败: em直连={direct_err}; akshare={akshare_err}; sina={exc}")
    if not out:
        raise RuntimeError("资金流返回为空")
    out.sort(key=lambda x: x["trade_date"])
    return out


# ---------------------------- sync helpers ----------------------------

def sync_profile(code: str, force: bool = False) -> dict:
    code = normalize_code(code)
    started = now_str()
    if not force:
        with db_conn() as conn:
            r = conn.execute("SELECT updated_at FROM company_profile WHERE code=?", (code,)).fetchone()
        if r and r["updated_at"]:
            try:
                age = (dt.datetime.now() - dt.datetime.strptime(r["updated_at"], "%Y-%m-%d %H:%M:%S")).days
                if age < 30:
                    return {"skipped": True, "rows": 0}
            except Exception:
                pass
    try:
        rec = fetch_profile_cninfo(code)
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO company_profile(code,name,full_name,industry,main_business,business_scope,intro,website,region,listing_date,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name, full_name=excluded.full_name, "
                "industry=excluded.industry, main_business=excluded.main_business, business_scope=excluded.business_scope, "
                "intro=excluded.intro, website=excluded.website, region=excluded.region, listing_date=excluded.listing_date, updated_at=excluded.updated_at",
                (code, rec["name"], rec["full_name"], rec["industry"], rec["main_business"], rec["business_scope"],
                 rec["intro"], rec["website"], rec["region"], rec["listing_date"], now_str()),
            )
        log_fetch("sync_profile", code, "", "ok", 1, "", started)
        return {"skipped": False, "rows": 1}
    except Exception as exc:
        log_fetch("sync_profile", code, "", "error", 0, str(exc), started)
        raise


def sync_financial(code: str) -> int:
    code = normalize_code(code)
    started = now_str()
    try:
        rows = fetch_financial_abstract(code)
        with db_conn() as conn:
            conn.executemany(
                "INSERT INTO financial_report(code,report_date,revenue,revenue_yoy,net_profit,net_profit_yoy,deducted_profit,roe,"
                "gross_margin,net_margin,debt_ratio,ocf,eps,current_ratio,quick_ratio,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(code,report_date) DO UPDATE SET revenue=excluded.revenue, revenue_yoy=excluded.revenue_yoy, "
                "net_profit=excluded.net_profit, net_profit_yoy=excluded.net_profit_yoy, deducted_profit=excluded.deducted_profit, "
                "roe=excluded.roe, gross_margin=excluded.gross_margin, net_margin=excluded.net_margin, debt_ratio=excluded.debt_ratio, "
                "ocf=excluded.ocf, eps=excluded.eps, current_ratio=excluded.current_ratio, quick_ratio=excluded.quick_ratio, updated_at=excluded.updated_at",
                [(code, r["report_date"], r.get("revenue"), r.get("revenue_yoy"), r.get("net_profit"), r.get("net_profit_yoy"),
                  r.get("deducted_profit"), r.get("roe"), r.get("gross_margin"), r.get("net_margin"), r.get("debt_ratio"),
                  r.get("ocf"), r.get("eps"), r.get("current_ratio"), r.get("quick_ratio"), now_str()) for r in rows],
            )
        log_fetch("sync_financial", code, rows[-1]["report_date"], "ok", len(rows), "", started)
        return len(rows)
    except Exception as exc:
        log_fetch("sync_financial", code, "", "error", 0, str(exc), started)
        raise


def sync_announcements(code: str, days: int = 365) -> int:
    code = normalize_code(code)
    started = now_str()
    today = dt.date.today()
    try:
        rows = fetch_announcements_cninfo(code, today - dt.timedelta(days=int(days)), today)
        if rows:
            with db_conn() as conn:
                conn.executemany(
                    "INSERT INTO announcement(code,publish_time,title,url,source,fetched_at) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(code,publish_time,title) DO UPDATE SET url=excluded.url, fetched_at=excluded.fetched_at",
                    [(code, r["publish_time"], r["title"], r["url"], "cninfo", now_str()) for r in rows],
                )
        log_fetch("sync_announcement", code, today.isoformat(), "ok", len(rows), "", started)
        return len(rows)
    except Exception as exc:
        log_fetch("sync_announcement", code, today.isoformat(), "error", 0, str(exc), started)
        raise


def sync_news(code: str) -> int:
    code = normalize_code(code)
    started = now_str()
    try:
        rows = fetch_news_em_direct(code)
        if rows:
            with db_conn() as conn:
                conn.executemany(
                    "INSERT INTO news_item(code,published_at,title,source,url,summary,fetched_at) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(code,url,title) DO UPDATE SET published_at=excluded.published_at, source=excluded.source, "
                    "summary=excluded.summary, fetched_at=excluded.fetched_at",
                    [(code, r["published_at"], r["title"], r["source"], r["url"], r["summary"], now_str()) for r in rows],
                )
        log_fetch("sync_news", code, dt.date.today().isoformat(), "ok", len(rows), "", started)
        return len(rows)
    except Exception as exc:
        log_fetch("sync_news", code, dt.date.today().isoformat(), "error", 0, str(exc), started)
        raise


def sync_moneyflow(code: str) -> int:
    code = normalize_code(code)
    started = now_str()
    try:
        rows = fetch_moneyflow_em(code)
        if rows:
            with db_conn() as conn:
                conn.executemany(
                    "INSERT INTO money_flow(code,trade_date,close,pct_chg,main_net,main_net_pct,super_large_net,super_large_pct,"
                    "large_net,large_pct,medium_net,medium_pct,small_net,small_pct) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(code,trade_date) DO UPDATE SET close=excluded.close, pct_chg=excluded.pct_chg, main_net=excluded.main_net, "
                    "main_net_pct=excluded.main_net_pct, super_large_net=excluded.super_large_net, super_large_pct=excluded.super_large_pct, "
                    "large_net=excluded.large_net, large_pct=excluded.large_pct, medium_net=excluded.medium_net, medium_pct=excluded.medium_pct, "
                    "small_net=excluded.small_net, small_pct=excluded.small_pct",
                    [(code, r["trade_date"], r.get("close"), r.get("pct_chg"), r.get("main_net"), r.get("main_net_pct"),
                      r.get("super_large_net"), r.get("super_large_pct"), r.get("large_net"), r.get("large_pct"),
                      r.get("medium_net"), r.get("medium_pct"), r.get("small_net"), r.get("small_pct")) for r in rows],
                )
        log_fetch("sync_moneyflow", code, rows[-1]["trade_date"] if rows else "", "ok", len(rows), "", started)
        return len(rows)
    except Exception as exc:
        log_fetch("sync_moneyflow", code, "", "error", 0, str(exc), started)
        raise


def sync_knowledge(code: str, announcement_days: int = 365, force_profile: bool = False) -> dict:
    """同步单只股票的知识库：公司资料、财务、公告、新闻、资金流。各子项失败互不影响。"""
    code = normalize_code(code)
    # 确保有基础名录（用于演示股识别）
    with db_conn() as conn:
        row = conn.execute("SELECT name FROM stock_basic WHERE code=?", (code,)).fetchone()
    if row is None:
        try:
            ensure_basic(code)
        except Exception:
            pass
    if is_demo_stock(code):
        return {"ok": True, "skipped": True, "message": "演示数据不联网同步知识库",
                "code": code, "profile": 0, "financial": 0, "announcements": 0, "news": 0, "moneyflow": 0, "errors": []}
    res = {"ok": False, "skipped": False, "code": code, "profile": 0, "financial": 0,
           "announcements": 0, "news": 0, "moneyflow": 0, "errors": []}
    success = 0
    try:
        r = sync_profile(code, force=force_profile)
        res["profile"] = "skipped(30天内已更新)" if r.get("skipped") else r.get("rows", 1)
        success += 1
    except Exception as exc:
        res["errors"].append(f"profile: {str(exc)[:120]}")
    for name, fn in (
        ("financial", lambda: sync_financial(code)),
        ("announcements", lambda: sync_announcements(code, days=announcement_days)),
        ("news", lambda: sync_news(code)),
        ("moneyflow", lambda: sync_moneyflow(code)),
    ):
        try:
            res[name] = fn()
            success += 1
        except Exception as exc:
            res["errors"].append(f"{name}: {str(exc)[:120]}")
    res["ok"] = success > 0
    return res
