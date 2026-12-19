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

CREATE TABLE IF NOT EXISTS company_profile (
    code TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    full_name TEXT DEFAULT '',
    industry TEXT DEFAULT '',
    main_business TEXT DEFAULT '',
    business_scope TEXT DEFAULT '',
    intro TEXT DEFAULT '',
    website TEXT DEFAULT '',
    region TEXT DEFAULT '',
    listing_date TEXT DEFAULT '',
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS financial_report (
    code TEXT NOT NULL,
    report_date TEXT NOT NULL,
    revenue REAL, revenue_yoy REAL,
    net_profit REAL, net_profit_yoy REAL,
    deducted_profit REAL,
    roe REAL, gross_margin REAL, net_margin REAL,
    debt_ratio REAL, ocf REAL, eps REAL,
    current_ratio REAL, quick_ratio REAL,
    updated_at TEXT,
    PRIMARY KEY (code, report_date)
);

CREATE TABLE IF NOT EXISTS announcement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    publish_time TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT DEFAULT '',
    source TEXT DEFAULT 'cninfo',
    fetched_at TEXT,
    UNIQUE (code, publish_time, title)
);
CREATE INDEX IF NOT EXISTS idx_ann_code_time ON announcement(code, publish_time);

CREATE TABLE IF NOT EXISTS news_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    published_at TEXT NOT NULL,
    title TEXT NOT NULL,
    source TEXT DEFAULT '',
    url TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    fetched_at TEXT,
    UNIQUE (code, url, title)
);
CREATE INDEX IF NOT EXISTS idx_news_code_time ON news_item(code, published_at);

CREATE TABLE IF NOT EXISTS money_flow (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL, pct_chg REAL,
    main_net REAL, main_net_pct REAL,
    super_large_net REAL, super_large_pct REAL,
    large_net REAL, large_pct REAL,
    medium_net REAL, medium_pct REAL,
    small_net REAL, small_pct REAL,
    PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS ml_daily (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, preclose REAL,
    volume REAL, amount REAL,
    turn REAL, pct_chg REAL,
    pe_ttm REAL, pb_mrq REAL, ps_ttm REAL, pcf_ttm REAL,
    is_st INTEGER DEFAULT 0, tradestatus INTEGER DEFAULT 1,
    PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS ml_valuation (
    code TEXT NOT NULL, trade_date TEXT NOT NULL,
    board_name TEXT DEFAULT '', close REAL,
    total_mv REAL, float_mv REAL,
    pe_ttm REAL, pb_mrq REAL, pcf_ttm REAL, ps_ttm REAL, peg REAL,
    total_shares REAL, free_shares REAL,
    PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS ml_moneyflow (
    code TEXT NOT NULL, trade_date TEXT NOT NULL,
    r0_net REAL, r0_ratio REAL, netamount REAL, ratioamount REAL, r0x_ratio REAL,
    PRIMARY KEY (code, trade_date)
);

CREATE TABLE IF NOT EXISTS ml_financial (
    code TEXT NOT NULL, report_date TEXT NOT NULL, ann_date TEXT DEFAULT '',
    revenue REAL, revenue_yoy REAL, net_profit REAL, net_profit_yoy REAL,
    deducted_profit REAL, roe REAL, gross_margin REAL, net_margin REAL,
    debt_ratio REAL, ocf REAL, eps REAL, current_ratio REAL, quick_ratio REAL,
    PRIMARY KEY (code, report_date)
);

CREATE TABLE IF NOT EXISTS ml_score (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    model_version TEXT NOT NULL,
    score REAL,
    predicted_return REAL,
    rank INTEGER,
    universe INTEGER,
    percentile REAL,
    created_at TEXT,
    PRIMARY KEY (code, trade_date, model_version)
);
CREATE INDEX IF NOT EXISTS idx_ml_score_date ON ml_score(trade_date, model_version);

CREATE TABLE IF NOT EXISTS chat_message (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL DEFAULT '',
    skill_id TEXT NOT NULL DEFAULT 'uzi-skill',
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_code_skill ON chat_message(code, skill_id, id);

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
