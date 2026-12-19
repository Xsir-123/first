# -*- coding: utf-8 -*-
"""用东财 F10 主要财务指标（RPT_F10_FINANCE_MAINFINADATA）拉取季度财务，带真实 NOTICE_DATE（PIT 公告日）。

写入 ml_financial：code, report_date, ann_date(真实公告日), revenue, revenue_yoy, net_profit, net_profit_yoy,
deducted_profit, roe, gross_margin, net_margin, debt_ratio, ocf(=JYXJLYYSR*revenue 近似), eps, current_ratio, quick_ratio。
用法：python scripts/ml_fetch_fin_em.py
"""
from __future__ import annotations

import concurrent.futures as cf
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.config import get_data_dir  # noqa: E402
from app.db import db_conn, init_db  # noqa: E402

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"


def _num(v):
    try:
        f = float(v)
        return f if f == f else None
    except Exception:
        return None


def fetch_fin(code: str) -> list[tuple]:
    sec = ("sh" if code.startswith("6") else ("bj" if code.startswith(("4", "8")) else "sz")) + code
    # 沪市用 600519.SH 格式
    secucode = code + (".SH" if code.startswith("6") else (".BJ" if code.startswith(("4", "8")) else ".SZ"))
    out = []
    page = 1
    while True:
        params = {"reportName": "RPT_F10_FINANCE_MAINFINADATA", "columns": "ALL",
                  "filter": f"(SECUCODE=\"{secucode}\")(REPORT_DATE>='2021-01-01')", "pageNumber": str(page), "pageSize": "50",
                  "sortColumns": "REPORT_DATE", "sortTypes": "-1", "source": "WEB", "client": "WEB"}
        last = None; data = None
        for _ in range(3):
            try:
                r = httpx.get(URL, params=params, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}, timeout=25)
                r.raise_for_status(); data = r.json(); break
            except Exception as exc:
                last = exc; time.sleep(0.8)
        if data is None:
            raise RuntimeError(str(last)[:100])
        res = data.get("result") or {}
        rows = res.get("data") or []
        for x in rows:
            rd = str(x.get("REPORT_DATE") or "")[:10]
            if not rd or rd < "2015-01-01":
                continue
            notice = str(x.get("NOTICE_DATE") or "")[:10]
            if not notice:
                continue  # 必须有真实公告日才能用于训练（保守）
            rev = _num(x.get("TOTALOPERATEREVE"))
            ocf_ratio = _num(x.get("JYXJLYYSR"))
            out.append((code, rd, notice, rev, _num(x.get("TOTALOPERATEREVETZ")), _num(x.get("PARENTNETPROFIT")),
                        _num(x.get("PARENTNETPROFITTZ")), _num(x.get("KCFJCXSYJLR")), _num(x.get("ROEJQ")),
                        _num(x.get("XSMLL")), _num(x.get("XSJLL")), _num(x.get("ZCFZL")),
                        (ocf_ratio * rev) if (ocf_ratio is not None and rev is not None) else None,
                        _num(x.get("EPSJB")), _num(x.get("LD")), _num(x.get("SD"))))
        pages = int(res.get("pages") or 1)
        if page >= pages:
            break
        page += 1
    return out


def main():
    init_db()
    logp = Path(get_data_dir()) / "ml_fin_em.log"
    logp.write_text("", encoding="utf-8")
    def log(m):
        with logp.open("a", encoding="utf-8") as f: f.write(m + "\n")
        print(m, flush=True)
    with db_conn() as conn:
        codes = [r["code"] for r in conn.execute("SELECT DISTINCT code FROM ml_daily WHERE code!='000300' ORDER BY code").fetchall()]
    t0 = time.time(); ok = 0; failed = []
    def work(code):
        try:
            return code, fetch_fin(code), None
        except Exception as exc:
            return code, [], str(exc)[:100]
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        for i, (code, rows, err) in enumerate(ex.map(work, codes), 1):
            if rows:
                with db_conn() as conn:
                    conn.execute("DELETE FROM ml_financial WHERE code=?", (code,))
                    conn.executemany(
                        "INSERT OR REPLACE INTO ml_financial(code,report_date,ann_date,revenue,revenue_yoy,net_profit,net_profit_yoy,deducted_profit,roe,gross_margin,net_margin,debt_ratio,ocf,eps,current_ratio,quick_ratio) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                ok += 1
            else:
                failed.append((code, err))
            if i % 25 == 0:
                log(f"[fin] {i}/{len(codes)} ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s")
    log(f"FIN_DONE ok={ok} failed={len(failed)} elapsed={time.time()-t0:.0f}s sample={failed[:5]}")


if __name__ == "__main__":
    main()
