# -*- coding: utf-8 -*-
"""SQLite 数据层：连接、建表、时间工具。"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Iterator

from .config import get_db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_basic (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    exchange TEXT DEFAULT '',
    industry TEXT DEFAULT '',
    list_date TEXT DEFAULT '',
    is_st INTEGER DEFAULT 0,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS trade_calendar (
    date TEXT PRIMARY KEY,
    is_open INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS watchlist (
    code TEXT PRIMARY KEY,
    note TEXT DEFAULT '',
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS daily_quote (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, pre_close REAL,
    volume REAL, amount REAL, pct_chg REAL, turnover_rate REAL,
    adj_factor REAL DEFAULT 1.0,
    PRIMARY KEY (code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_quote_code_date ON daily_quote(code, trade_date);

CREATE TABLE IF NOT EXISTS valuation_daily (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    pe_ttm REAL, pb REAL, ps_ttm REAL, total_mv REAL,
    PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT, code TEXT, trade_date TEXT, status TEXT,
    rows INTEGER DEFAULT 0, message TEXT,
    started_at TEXT, finished_at TEXT
);

CREATE TABLE IF NOT EXISTS decision_card (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    total_score REAL,
    direction TEXT,
    confidence TEXT,
    sub_scores TEXT,
    reasons TEXT,
    risks TEXT,
    key_levels TEXT,
    action_hint TEXT,
    invalidate_if TEXT,
    data_as_of TEXT,
    rule_version TEXT,
    llm_status TEXT DEFAULT 'not_requested',
    llm_action TEXT,
    llm_confidence TEXT,
    llm_summary TEXT,
    llm_reasons TEXT,
    llm_risks TEXT,
    llm_model TEXT,
    llm_error TEXT,
    final_action TEXT,
    final_confidence TEXT,
    fusion_note TEXT,
    created_at TEXT,
    UNIQUE(code, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_card_code_date ON decision_card(code, trade_date);

CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    initial_cash REAL NOT NULL,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS paper_order (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    price REAL NOT NULL,
    trade_date TEXT NOT NULL,
    fee REAL NOT NULL DEFAULT 0,
    amount REAL NOT NULL DEFAULT 0,
    note TEXT DEFAULT '',
    source TEXT DEFAULT 'manual',
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_paper_order_account ON paper_order(account_id, trade_date, id);
"""


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def db_conn() -> Iterator[sqlite3.Connection]:
    path = get_db_path()
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_conn() as conn:
        conn.executescript(SCHEMA)


def log_fetch(job: str, code: str = "", trade_date: str = "", status: str = "ok",
              rows: int = 0, message: str = "", started_at: str | None = None) -> None:
    started_at = started_at or now_str()
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO fetch_log(job, code, trade_date, status, rows, message, started_at, finished_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (job, code, trade_date, status, int(rows), (message or "")[:500], started_at, now_str()),
            )
    except Exception:
        # 日志失败不能影响主流程
        pass
