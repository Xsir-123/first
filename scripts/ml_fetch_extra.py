# -*- coding: utf-8 -*-
"""为 v3 训练面板抓取正交数据：东财估值/行业历史、新浪资金流历史、新浪财务摘要（季度）。

产物表（均在 data/astock.db，本地不入 Git）：
    ml_valuation   code, trade_date, board_name, total_mv, float_mv, pe_ttm, pb_mrq, pcf_ttm, ps_ttm, peg,...
    ml_moneyflow   code, trade_date, r0_net, r0_ratio, netamount, ratioamount, r0x_ratio
    ml_financial   code, report_date, ann_date(按法定披露截止日近似 PIT), revenue, roe, ...

用法：python scripts/ml_fetch_extra.py [--parts valuation,moneyflow,financial]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import sys
import time
from pathlib import Path

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, init_db  # noqa: E402
from app.providers import FIN_METRICS, _num_val  # noqa: E402

VAL_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
VAL_COLS = ("SECURITY_CODE,BOARD_NAME,TRADE_DATE,TOTAL_MARKET_CAP,NOTLIMITED_MARKETCAP_A,CLOSE_PRICE,"
            "PE_TTM,PB_MRQ,PCF_OCF_TTM,PS_TTM,PEG_CAR,TOTAL_SHARES,FREE_SHARES_A")
SINA_MF = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_zjlrqs"
LOG = lambda m: (print(m, flush=True), _log(m))


def _log(msg: str) -> None:
    try:
        with (Path(get_data_dir()) / "ml_extra.log").open("a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def _sym(code: str) -> str:
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def fetch_valuation(code: str) -> list[tuple]:
    rows = []
    page = 1
    while True:
        params = {"reportName": "RPT_VALUEANALYSIS_DET", "columns": VAL_COLS,
                  "filter": f"(SECURITY_CODE=\"{code}\")(TRADE_DATE>='2018-05-01')",
                  "pageNumber": str(page), "pageSize": "1000", "sortColumns": "TRADE_DATE", "sortTypes": "1",
                  "source": "WEB", "client": "WEB"}
        last = None
        data = None
        for _ in range(3):
            try:
                r = httpx.get(VAL_URL, params=params, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}, timeout=25)
                r.raise_for_status()
                data = r.json()
                break
            except Exception as exc:
                last = exc
                time.sleep(1.0)
        if data is None:
            raise RuntimeError(str(last)[:100])
        res = data.get("result") or {}
        for x in (res.get("data") or []):
            d = str(x.get("TRADE_DATE") or "")[:10]
            if not d:
                continue
            rows.append((code, d, x.get("BOARD_NAME") or "", _num_val(x.get("CLOSE_PRICE")), _num_val(x.get("TOTAL_MARKET_CAP")),
                         _num_val(x.get("NOTLIMITED_MARKETCAP_A")), _num_val(x.get("PE_TTM")), _num_val(x.get("PB_MRQ")),
                         _num_val(x.get("PCF_OCF_TTM")), _num_val(x.get("PS_TTM")), _num_val(x.get("PEG_CAR")),
                         _num_val(x.get("TOTAL_SHARES")), _num_val(x.get("FREE_SHARES_A"))))
        pages = int(res.get("pages") or 1)
        if page >= pages:
            break
        page += 1
    return rows


def fetch_moneyflow(code: str) -> list[tuple]:
    last = None
    data = None
    for _ in range(3):
        try:
            r = httpx.get(SINA_MF, params={"daima": _sym(code)}, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}, timeout=25)
            r.raise_for_status()
            data = r.json()
            break
        except Exception as exc:
            last = exc
            time.sleep(1.0)
    if data is None:
        raise RuntimeError(str(last)[:100])
    out = []
    for x in (data or []):
        d = str(x.get("opendate") or "")[:10]
        if not d or d < "2018-05-01":
            continue
        out.append((code, d, _num_val(x.get("r0_net")), _num_val(x.get("r0_ratio")), _num_val(x.get("netamount")),
                    _num_val(x.get("ratioamount")), _num_val(x.get("r0x_ratio"))))
    return out


def _ann_date(report_date: str) -> str:
    """按法定披露截止日近似 PIT（保守：只在法定截止日之后才可用）。"""
    y, m, d = [int(x) for x in report_date.split("-")]
    if m == 12:
        return f"{y + 1}-04-30"
    if m == 3:
        return f"{y}-04-30"
    if m == 6:
        return f"{y}-08-31"
    if m == 9:
        return f"{y}-10-31"
    return f"{y}-{m:02d}-{d:02d}"


def fetch_financial(code: str) -> list[tuple]:
    import akshare as ak
    df = ak.stock_financial_abstract(symbol=code)
    if df is None or len(df) == 0 or "指标" not in df.columns:
        raise RuntimeError("financial empty")
    pcs = sorted([c for c in df.columns if str(c).isdigit() and str(c) >= "20150101"], reverse=True)
    out = []
    for pc in pcs:
        rd = f"{pc[:4]}-{pc[4:6]}-{pc[6:8]}"
        rec = {"report_date": rd, "ann_date": _ann_date(rd)}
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
        out.append((code, rd, rec["ann_date"], rec.get("revenue"), rec.get("revenue_yoy"), rec.get("net_profit"),
                    rec.get("net_profit_yoy"), rec.get("deducted_profit"), rec.get("roe"), rec.get("gross_margin"),
                    rec.get("net_margin"), rec.get("debt_ratio"), rec.get("ocf"), rec.get("eps"),
                    rec.get("current_ratio"), rec.get("quick_ratio")))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parts", default="valuation,moneyflow,financial")
    ap.add_argument("--limit", type=int, default=0, help="调试用：只处理前 N 只")
    args = ap.parse_args()
    init_db()
    logp = Path(get_data_dir()) / "ml_extra.log"
    if logp.exists():
        logp.write_text("", encoding="utf-8")
    with db_conn() as conn:
        codes = [r["code"] for r in conn.execute("SELECT DISTINCT code FROM ml_daily WHERE code!='000300' ORDER BY code").fetchall()]
    if args.limit:
        codes = codes[:args.limit]
    parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    LOG(f"[extra] START codes={len(codes)} parts={parts}")

    if "valuation" in parts:
        t0 = time.time(); ok = 0; failed = []
        def work_val(c):
            try:
                return c, fetch_valuation(c), None
            except Exception as exc:
                return c, [], str(exc)[:100]
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            for i, (c, rows, err) in enumerate(ex.map(work_val, codes), 1):
                if rows:
                    with db_conn() as conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO ml_valuation(code,trade_date,board_name,close,total_mv,float_mv,pe_ttm,pb_mrq,pcf_ttm,ps_ttm,peg,total_shares,free_shares) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    ok += 1
                else:
                    failed.append((c, err))
                if i % 25 == 0:
                    LOG(f"[valuation] {i}/{len(codes)} ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s")
        LOG(f"[valuation] DONE ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s sample={failed[:4]}")

    if "moneyflow" in parts:
        t0 = time.time(); ok = 0; failed = []
        def work_mf(c):
            try:
                return c, fetch_moneyflow(c), None
            except Exception as exc:
                return c, [], str(exc)[:100]
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            for i, (c, rows, err) in enumerate(ex.map(work_mf, codes), 1):
                if rows:
                    with db_conn() as conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO ml_moneyflow(code,trade_date,r0_net,r0_ratio,netamount,ratioamount,r0x_ratio) VALUES(?,?,?,?,?,?,?)", rows)
                    ok += 1
                else:
                    failed.append((c, err))
                if i % 25 == 0:
                    LOG(f"[moneyflow] {i}/{len(codes)} ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s")
        LOG(f"[moneyflow] DONE ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s sample={failed[:4]}")

    if "financial" in parts:
        t0 = time.time(); ok = 0; failed = []
        def work_fin(c):
            try:
                return c, fetch_financial(c), None
            except Exception as exc:
                return c, [], str(exc)[:100]
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            for i, (c, rows, err) in enumerate(ex.map(work_fin, codes), 1):
                if rows:
                    with db_conn() as conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO ml_financial(code,report_date,ann_date,revenue,revenue_yoy,net_profit,net_profit_yoy,deducted_profit,roe,gross_margin,net_margin,debt_ratio,ocf,eps,current_ratio,quick_ratio) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    ok += 1
                else:
                    failed.append((c, err))
                if i % 20 == 0:
                    LOG(f"[financial] {i}/{len(codes)} ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s")
        LOG(f"[financial] DONE ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s sample={failed[:4]}")
    LOG("[extra] ALL DONE")


if __name__ == "__main__":
    main()
