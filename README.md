# 自选股决策小工具（astock）

> 个人自用的 A 股自选股分析工具：**每天盘后拉数据 → 规则打分 → LLM 综合分析 → 给出买入/增持/持有/观望/减持/卖出建议 → 模拟交易验证**。
> 技术栈：Python 3.12 + FastAPI + SQLite + Vue 3（免构建全局构建版）+ ECharts。

> ⚠️ 免责声明：仅用于个人学习与研究。规则结论、LLM 分析、回测与模拟盘均不构成投资建议，不承诺任何收益。股市有风险，决策请独立判断。

---

## 1. 功能一览

| 模块 | 内容 |
|---|---|
| **自选总览** | 5–10 只自选股一张表：现价、涨跌、综合分、规则倾向、最终建议、置信度、LLM 状态、主要风险；支持加/删自选、一键「立即更新（拉行情+分析）」 |
| **个股详情** | K 线（均线/成交量/MACD，可缩放）+ 完整**决策卡**：最终建议、规则分与四维子分、LLM 综合分析（摘要/理由/风险）、关键价位、操作建议、失效条件、估值/大盘辅助数据 |
| **股票知识库（v1.1.0）** | 个股详情页新增知识库面板：公司资料、财务摘要（近 12 期）、资金流（近 120 日）、公告（近一年）、个股新闻；全部存本地 SQLite，带来源说明，并自动进入 LLM 综合分析的 `knowledge` 上下文 |
| **规则引擎** | 趋势/量能/估值/市场环境四维打分（估值与大盘缺失时自动降权/重归一化），每条结论带数字解释与规则版本 |
| **LLM 综合分析** | 兼容 OpenAI 接口（默认 DeepSeek）：读取已算好的行情/指标/规则/估值/大盘 JSON → 输出结构化建议（action/confidence/summary/reasons/risks）；**规则与 LLM 冲突时最终建议收敛为「观望」**；未配置 Key 或调用失败自动回退规则结论 |
| **模拟交易（类同花顺模拟盘）** | 多账户、初始资金、按交易日收盘价买卖、**T+1**、100 股整数倍、佣金/过户费/印花税、持仓与盈亏、**每日净值曲线 vs 沪深300**、最大回撤/年化等指标；支持「按最新决策卡建议模拟交易」；不接实盘 |
| **系统 / 日志** | 页面内配置 LLM（存 `data/llm.json`，不入 git）、查看抓取日志、手动运行每日任务 |
| **轻量回测** | `scripts/backtest.py`：用历史数据逐日计算规则，统计偏多/偏空信号后 5/10/20 个交易日的方向正确率与平均收益（不含 LLM/估值，未扣费） |

**最终建议的取值**：`买入 / 增持 / 持有 / 观望 / 减持 / 卖出`（数据不足时直接给出「观望」并说明）。

---

## 2. 快速开始（Windows PowerShell）

> 本机已装好 Python 3.12（`C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe`）与 `uv 0.13.1`。
> 仓库已经内置 `frontend/dist`（Vue 3 免构建版），**不需要 npm / node 构建**。

```powershell
cd D:\deepseekharnesswork\股票\astock

# 1) 创建 Python 3.12 虚拟环境（仓库里的 .venv 如已存在可跳过）
uv venv --python "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe" .venv
# 或：py -3.12 -m venv .venv

# 2) 安装依赖
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
# 或：.\.venv\Scripts\Activate.ps1 ; pip install -r requirements.txt

# 3) 准备数据（二选一）
# A. 离线演示数据（虚构名称与行情，仅供预览界面/模拟交易）
.\.venv\Scripts\python.exe scripts\seed_demo.py --force --reset-paper
# B. 真实数据（akshare 主 / baostock 备）
.\.venv\Scripts\python.exe scripts\backfill.py --codes 600519,000001,300750 --years 2

# 4) 启动 Web（默认 http://127.0.0.1:8000）
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

打开浏览器访问 <http://127.0.0.1:8000>；接口文档：<http://127.0.0.1:8000/docs>。

> 若 `uv` 在你的终端提示缓存目录不可写，可设 `$env:UV_CACHE_DIR="D:\deepseekharnesswork\股票\astock\.uv-cache"`，或直接用 `py -3.12 -m venv .venv` + `pip install -r requirements.txt`。

当前本地数据库里已有：5 只演示股票（名称带「演示·」，虚构行情）+ 3 只真实股票（600519 贵州茅台、000001 平安银行、300750 宁德时代，均已回填）；`scripts/backfill.py` 可随时增加你的真实自选股。

---

## 3. 配置 LLM 综合分析

LLM 是**可选增强**：不配置时规则引擎照常出决策卡；配置后才会有「LLM 综合分析」段落和融合建议。

### 方式 A（推荐）：页面配置
打开顶部「**系统 / 日志**」→「LLM 综合分析配置」→ 填 `Base URL`、`模型名`、`API Key` → 保存。
保存到 `data/llm.json`，**不入 git、不上传**。默认：
- `LLM_BASE_URL=https://api.deepseek.com/v1`
- `LLM_MODEL=deepseek-chat`

### 方式 B：`.env`
复制 `.env.example` 为 `.env`，填写 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`。

### 触发方式
- 个股详情页：点「**重新分析（含 LLM）**」→ 刷新行情 + 规则 + LLM。
- 自选总览 / 系统页：点「**立即更新**」/「立即运行每日任务」→ 逐只重新生成（已配置 Key 时自动带 LLM）。
- 命令行：`python scripts\daily_run.py`（`--no-llm` 只用规则）。

### 融合规则（规则 + LLM → 最终建议）
| 规则倾向 | LLM 方向 | 最终建议 |
|---|---|---|
| 偏多 | 买入/增持 | 采用 LLM 建议（买入/增持），置信度取规则与 LLM 的保守值 |
| 偏多 | 中性（持有/观望） | 观望 |
| 偏多 | 卖出/减持 | **信号冲突 → 观望，置信度低** |
| 偏空 | 卖出/减持 | 采用 LLM 建议（卖出/减持） |
| 偏空 | 中性 | 观望 |
| 偏空 | 买入/增持 | **信号冲突 → 观望，置信度低** |
| 中性 | 买入/增持 | 观望（等待确认），置信度低 |
| 中性 | 卖出/减持 | 减持/卖出 |
| 中性 | 持有/观望 | 观望/持有 |

LLM 只允许输出 JSON：`{action, confidence, summary, reasons[], risks[]}`；返回非法 action 或解析失败按调用失败处理，自动回退规则结论。**LLM 不参与任何数字计算**，所有行情/指标/评分都来自本地计算与数据库。

---

## 4. 数据来源与口径

| 数据 | 来源（按优先级） | 说明 |
|---|---|---|
| 个股日线 | akshare `stock_zh_a_hist_em` → baostock `query_history_k_data_plus` | 不复权价入库 + 前复权因子用于指标；akshare 1.20.82 接口改名已适配 |
| 前复权因子 | akshare qfq 收盘 / 原始收盘 | qfq 失败时因子=1.0 并记日志；baostock 源时 adj_factor=1.0 |
| 沪深300 指数 | akshare `index_zh_hist_em` → `index_zh_daily_sina` → baostock | 存同一张 `daily_quote`，代码 `000300.SH` |
| 交易日历 | akshare `calendar_trade_date_hist_sina` | 失败时退化为工作日判断 |
| 估值 PE(TTM)/PB | akshare `stock_zh_valuation_baidu`（近一年） | 入库 `valuation_daily`，规则用近一年分位；失败则该维度缺失、不阻塞 |
| 股票名称/行业/上市日 | akshare `stock_individual_info_em` → baostock `query_stock_basic` / `query_stock_industry` | 东财接口失败时由 baostock 补充 |

- **保留原始行情**：`daily_quote` 存不复权价 + `adj_factor`；技术指标全部按「`price * adj_factor`」的前复权口径计算；模拟交易按**不复权收盘价**撮合。
- **幂等**：抓取全部 `INSERT ... ON CONFLICT DO UPDATE`；重复运行不产生重复行。
- **日志**：每次同步写 `fetch_log`（页面「系统 / 日志」可见）。
- **数据延迟**：日线数据在交易日收盘后更新；非交易日回填到最近交易日。
- 如果某个数据源连不上或接口变动：自动 fallback，仍失败则记录错误，**不会用脏数据/编造数据出决策卡**。

---

## 5. 规则打分说明（`backend/app/rules.py` / `scoring.py`）

**四维**（`rule_version = v1.0`）：
- 趋势（权重 0.40）：收盘 > MA20 > MA60（±15）、均线多头/空头排列（±8）、MACD 零轴上下多空（±8 / ±4）、RSI6 超买/超卖（-8 / +4）、放量突破/跌破 20 日高/低点（±7）、20 日乖离过大（∓5）
- 量能（0.20）：量比 ≥1.5 收涨/收跌（±10）、换手率 ≥20% 过热（-5）
- 估值（0.25，有数据才参与）：PE(TTM) 为负（-8）、PE 近一年分位 ≥80% / ≤20%（∓8）、PB 分位 ≥80% / ≤20%（∓5）
- 市场环境（0.15，有指数数据才参与）：沪深300 与 MA20/MA60 的多空位置（±6 / ±3）

**合成**：每个维度分 = `clamp(50 + 该维度规则分总和, 0, 100)`；缺失维度时按剩余维度权重重新归一化；总分 = 加权平均。
**方向阈值**：总分 ≥ 62 偏多；≤ 38 偏空；其余中性。**置信度**按「同向维度个数 + 数据完整度」分为高/中/低（细节见代码）。
**关键价位**：近 20/60 日高低点、MA20/MA60、bol 等（前复权口径）。
**注意**：权重是初始经验值，**尚未经过充分回测校准**；请用 `scripts/backtest.py` 与自己的观察期验证，不要当圣杯。

---

## 6. 模拟交易（`backend/app/paper.py`）

- 模型：`paper_account`（初始资金、名称）+ `paper_order`（委托流水）；现金、持仓、已实现盈亏全部由委托流水按 `(trade_date, id)` 顺序重放得到，**可追溯**。
- 成交价：委托交易日的**收盘价**（盘后模拟委托）。不填日期默认取该股票最新交易日。该日无行情（停牌/非交易日）拒绝成交。
- **T+1**：当日买入的股份当日 `sellable=0`，下一个交易日（委托日期变化）解锁全部持仓；当日卖出不可超可卖数量。
- **数量**：买入/卖出均为 100 股整数倍；不支持融资融券、做空、零股、分红送股、配股（模拟期按价格变动算盈亏）。
- **费用**：佣金 0.025%（最低 5 元，双向）+ 过户费 0.001%（双向）+ 印花税 0.05%（仅卖出）；可在 `.env` 覆盖（见 config.py）。
- **按决策卡建议模拟交易**（`POST /api/paper/accounts/{id}/apply-signal`）：
  - 最终建议 买入/增持 → 用「可用资金 × 选定比例」买入，向下取整到 100 股；资金不足一手会提示（例如 10 万账户买不起一手贵州茅台）。
  - 卖出 → 卖出全部可卖；减持 → 卖出一半可卖（取整百）；持有/观望 → 不交易。
- **净值曲线**：从账户第一笔委托日到最新行情日，按每日收盘价对持仓市值重估，得到总资产序列；同时给出同起点沪深300（初始资金按指数比例折算）用于对比。
- **指标**：总收益率、已实现盈亏、浮动盈亏、最大回撤、年化收益率（按 252 交易日）、沪深300 同期收益。
- 删除账户会连同其委托一起删除（不可恢复，会二次确认）。

---

## 7. 轻量回测

```powershell
.\.venv\Scripts\python.exe scripts\backtest.py --years 1 --horizons 5,10,20
```
- 对自选股历史每交易日，只用截至当日数据算规则（无估值、无 LLM）；
- 规则偏多/偏空信号：次日开盘进，持有 h 日收盘出，前复权，未扣交易费用；
- 输出各方向、各持有期的样本数、方向正确率、平均收益——**只用于检验规则有没有边际信息**。

---

## 8. 每日自动化

```powershell
.\.venv\Scripts\python.exe scripts\daily_run.py
```
Windows 任务计划（工作日 17:30）：
```powershell
schtasks /Create /SC DAILY /ST 17:30 /TN "astock_daily" /TR "D:\deepseekharnesswork\股票\astock\.venv\Scripts\python.exe D:\deepseekharnesswork\股票\astock\scripts\daily_run.py"
```
或直接用页面按钮「立即更新」。

---

## 9. 项目结构

```text
astock/
├─ backend/
│  ├─ app/
│  │  ├─ main.py          FastAPI 入口 + 静态前端托管
│  │  ├─ api.py           REST 路由（自选/决策/模拟/设置/日志）
│  │  ├─ config.py        配置（路径/版本/LLM/费率）
│  │  ├─ db.py            SQLite 连接、建表、fetch_log
│  │  ├─ providers.py     数据源适配（akshare/baostock/估值/日历/公司资料/财务/公告/新闻/资金流）
│  │  ├─ knowledge.py     知识库读取、时点过滤、给 LLM 的知识包
│  │  ├─ indicators.py    MA/MACD/KDJ/RSI/BOLL/ATR/量比等
│  │  ├─ rules.py         规则库（确定性、可解释）
│  │  ├─ scoring.py       维度分/总分/方向/置信度/关键位/建议
│  │  ├─ llm.py           OpenAI 兼容客户端 + 结果校验 + 融合规则
│  │  ├─ decision.py      决策卡编排（规则+LLM+落库）
│  │  ├─ jobs.py          每日任务
│  │  └─ paper.py         模拟交易引擎
│  └─ tests/              25 个 pytest 用例（指标/打分/LLM/模拟/API）
├─ frontend/dist/         已构建的免打包 Vue 3 应用（index.html/app.js/styles.css/vendor）
├─ scripts/               init_db / seed_demo / backfill / daily_run / backtest
├─ data/                  SQLite 数据库、llm.json（git 忽略）
├─ requirements.txt
├─ .env.example
├─ pytest.ini
└─ README.md
```

**数据库表**：`stock_basic`、`watchlist`、`daily_quote`、`valuation_daily`、`trade_calendar`、`decision_card`、`fetch_log`、`paper_account`、`paper_order`、`company_profile`、`financial_report`、`announcement`、`news_item`、`money_flow`（共 14 张）。

**主要 API**：
- `GET /api/meta`
- `GET/POST/DELETE /api/watchlist[/{code}]`
- `GET /api/decisions/latest`
- `GET /api/stocks/{code}/detail`
- `POST /api/stocks/{code}/analyze` `{use_llm, refresh}`
- `GET /api/stocks/{code}/knowledge`（公司资料/财务/公告/新闻/资金流）
- `POST /api/stocks/{code}/knowledge/sync`（从公开数据源同步该股知识库）
- `POST /api/jobs/run` `{use_llm}`；`GET /api/jobs/logs`
- `GET/PUT /api/settings/llm`
- `GET/POST /api/paper/accounts`；`GET/DELETE /api/paper/accounts/{id}`
- `GET/POST /api/paper/accounts/{id}/orders`
- `POST /api/paper/accounts/{id}/apply-signal`

---

## 10. 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```
本机系统临时目录不可写、pytest 内置 `tmp_path` 受 ACL 影响，因此 `backend/tests/conftest.py` 自定义了 `tmp_path`（在 `data/` 下由 Python 创建临时目录并在用例结束清理）；`pytest.ini` 关闭了 cacheprovider。当前结果：**25 passed**。

测试覆盖：指标计算（含前复权/不足 60 日）、打分（偏多/偏空/缺估值与大盘/数据不足）、LLM 解析/校验/融合（同向/冲突/中性）、模拟交易（T+1、费用、整百股、资金不足、按信号买卖）、API（自选、分析、详情、设置、任务、模拟全流程）。

---

## 11. Git 与回滚

本目录是独立的本地 Git 仓库（`astock/.git`），当前分支 `main`，已做提交并打标签 `v1.0.0`；远端 `origin` 已指向 `https://github.com/Xsir-123/first.git`（仓库原有初始 README 保留在 `README.original.md`）。
```powershell
cd D:\deepseekharnesswork\股票\astock
git status
git log --oneline --decorate
git tag
# 回滚示例
git checkout <commit>            # 查看旧版本（只读）
git reset --hard <commit>        # 强制回到旧版本（丢弃之后改动，确认后再用）
```
**推送到 GitHub**（本机当前没有 GitHub 登录/凭据；配置 Personal Access Token 后执行）：
```powershell
git -c http.sslBackend=openssl -c http.proxy=http://127.0.0.1:7897 push -u origin main --tags
```
（若本机可直连 GitHub 可去掉代理参数；Token 可通过 Git Credential Manager / `gh auth login` 配置。）
之后每次修改：`git add -A && git commit -m "说明"`。

---

## 12. 站在哪些项目肩膀上

| 项目 | 我们借鉴/使用的 |
|---|---|
| **akshare / baostock** | 直接作为数据源依赖使用（行情、指数、交易日历、基础信息） |
| **Sequoia-X** | 借鉴其「Provider 抽象 + 多源 fallback + 交易日历校验 + SQLite 增量」的架构思想与项目体量感；因其仓库**缺 LICENSE 文件**，未复制其代码（自研 providers.py） |
| **daily_stock_analysis（MIT）** | 借鉴 20 个策略 YAML 的组织思路、screening 分层（filter/scorer/ranker/risk）与决策仪表盘/推送的信息结构；未整体引入其约 50 万行代码与 LLM 主流程 |
| **myhhub/stock（Apache-2.0）** | 参考其指标公式、K 线形态与选股条件口径（如放量上涨、均线多头、突破平台、回踩年线、海龟、放量跌停）；未使用其 MySQL/TA-Lib/tornado/easyTrader 旧运行栈；规则经过重新实现，Apache-2.0 归属保留给原作者 |
| **tick-stock-panel（工作台 MIT / Tivelo 非商用）** | 借鉴其回测约束清单（T+1、涨跌停、费用、滑点、滚动样本外、证据链）与模拟盘/规则设计的思路；未 fork 整套，前端独立用 Vue 3 而非其 React，未引入 Tivelo 引擎 |
| **QUANTAXIS（MIT）** | 仅保留理念参考（数据/回测分层、QIFI），V1 未引入 |
| 前端 | Vue 3（全局构建版）+ ECharts（均为本地 vendor 文件，无 CDN 依赖） |

> 说明：本机沙箱限制导致 `node` 无法 spawn 子进程（Vite/esbuild 不可用），因此前端采用 **Vue 3 运行时编译的免构建静态包**（`frontend/dist/`），由 FastAPI 直接托管；在普通环境仍可用 `npm i vite @vitejs/plugin-vue` 方式替换重写为 Vite 工程。

---

## 13. 已知限制（诚实说明）

1. **规则权重未经过长期样本外校准**；`scripts/backtest.py` 只是简单方向检验，不是组合级净值回测（未扣费）。
2. **LLM 已用真实 DeepSeek Key 实测**：对 600001、600519 的「重新分析（含 LLM）」均返回 `llm_status=ok`（约 2–3 秒），能给出摘要、支持理由与风险；Key 存在本地 `data/llm.json`（已 gitignore，不进仓库）。真实模型偶尔格式异常时仍会按失败回退规则结论；LLM 可能出错，其结论不构成投资建议。
3. **数据源为免费公开接口**：可能限流、超时或接口改名；已做 akshare→baostock fallback 与失败日志，但不保证永远可用。本环境中 akshare 个别东财/深交所站点 SSL 不稳定，因此部分数据实际由 baostock 提供。
4. **模拟交易简化**：收盘价成交、不含分红送股/配股/涨跌停封单无法成交的排队模拟、不含融资融券与做空；费率可配置。
5. **演示数据是虚构的**：名称以「演示·」开头，行情由随机过程生成，仅用于预览界面与模拟交易，**不是真实行情**。
6. 当前仓库的 `data/` 已被 git 忽略；数据库、LLM Key 文件不会进入版本库。

---

## 14. 股票知识库（v1.1.0）

每只真实股票在本地 SQLite 里存五类“知识”，供详情页展示和 LLM 综合判断：

| 表 | 内容 | 来源 | 说明 |
|---|---|---|---|
| `company_profile` | 公司全称、行业、主营业务、经营范围、机构简介、网站、上市日期 | 巨潮资讯 `stock_profile_cninfo` | 30 天内不重复拉取 |
| `financial_report` | 近 12 期：营业总收入、营收同比、归母净利润、净利同比、扣非净利、ROE、毛利率、净利率、资产负债率、经营现金流、EPS、流动/速动比率 | 新浪/akshare `stock_financial_abstract` | **报告期口径，未含公告日期**；季报/中报/三季报为年初至报告期末累计 |
| `announcement` | 公告标题、公告时间、链接（最近一年） | 巨潮资讯 `stock_zh_a_disclosure_report_cninfo` | 与 `code+publish_time+title` 去重 |
| `news_item` | 个股新闻标题、时间、来源、链接、摘要（最近 30 条） | 东方财富搜索接口（httpx 直连） | 用 `code+publish_time` 时间过滤；LLM 只看标题日期来源 |
| `money_flow` | 近 120 交易日：主力净额/净占比、超大单/大单/中单/小单 | 东方财富资金流优先；失败自动回退新浪 `r0_net` 口径 | 东财限流/SSL 失败时新浪兜底（无超大/大/中/小拆分，界面显示 —）；主力=超大单+大单（新浪回退为 r0_net 主力口径） |

**采集入口**：
- 个股详情页「**更新知识库**」按钮（同步五类，约 10–30 秒；个别源失败自动跳过并在消息中提示）；
- `python scripts/knowledge_sync.py`（默认全部自选；`--codes 600519,000001 --days 365 --force-profile`）；
- `python scripts/backfill.py` / `daily_run.py` / 自选页「立即更新」/ 加自选自动分析都会顺带同步；
- 演示股票（名称以「演示·」开头）自动跳过，不联网取真实知识。

**LLM 怎么用**：`decision._build_llm_context` 会附加 `knowledge` 字段（公司行业/主营、最近 4 期财务（亿元/百分比）、资金流最新与 5/20 日主力净额、最近 8 条公告与 8 条新闻标题），并在 system prompt 里要求引用时注明报告期/日期、不臆测正文。已实测 600519 的 LLM 回答引用了 2026 三季报 ROE 24.47%/毛利率 89.58%/负债率 11.9%、12-18 的 320 亿中期分红新闻与 12-12 权益分派公告。

**存储与扩容（SQLite 评估）**：
- 知识库内容确实全部存本地 `data/astock.db`；当前全库约 **1.2 MB**，`get_knowledge` 读取单只股票的完整知识（资料+12 期财务+40 公告+30 新闻+120 天资金流）实测约 **2–3 ms**。
- 自选 5–10 只、长期每日更新，用 SQLite 完全够用（主键/索引按 `code + 日期` 查询，带 `LIMIT`）。
- 会变慢的是无索引的 `LIKE '%关键字%'` 全文扫描、把全市场多年新闻/研报都塞进一个库、以及并发写入/复杂分析。真到那一步（全市场 5000 只、多年新闻全文、数 GB 以上）再迁移：新闻/研报文本用 DuckDB/Parquet 或 PostgreSQL + FTS/向量检索，SQLite 继续做本地小库；单机当前不必换。
- 提高容量上限的做法：加 `FTS5` 虚拟表做全文检索、按年份归档旧公告/新闻、保留现有 `(code, 日期)` 复合索引、不要 `SELECT *` 全表扫描。

**时点与限制**：
- 公告/新闻按发布日 ≤ 分析交易日过滤；财务按 `report_date <=` 过滤；回测（`scripts/backtest.py`）仍只用行情规则，不含本知识库与 LLM，避免未来函数；财务未存公告日期，若将来做含财务的严格回测需补公告日字段。
- 新闻来自关键词搜索，含少量泛市场文章；LLM 只作线索、正文摘要限制 500 字；不保证完整性。
- 知识库全部存本地 `data/astock.db`，不进 Git；数据版权归上游，仅供个人研究。

---

## 15. 更新记录

- **v1.2.0**（2026-12-19）UI 质感升级 + 字体调节：
  - **字体调节**：顶栏新增 `A− / 百分比 / A+`，5 档（92% / 100% / 112% / 125% / 140%），点击百分比恢复标准；设置写入 localStorage 自动记住；CSS 全站字号统一用 `calc(px * var(--font-scale))` 缩放，ECharts 图例/坐标轴/提示字号同步缩放；字体放到 125%+ 时详情页自动改为单列、窄表格横向滚动、卡片内元素自动换行；点击顶栏或 A+/A− 立即生效。
  - **材质**：毛玻璃 topbar/卡片（backdrop-filter blur + saturate）、柔阴影、渐变网格背景 + 缓慢漂移的极光层、SVG 颗粒纹理（feTurbulence）、按钮/输入框渐变内高光。
  - **动效**：卡片/页头弹性渐入、IntersectionObserver 滚动渐入、按钮 hover 上浮/按下回弹、导航高亮光晕、表格行/标签过渡；支持 `prefers-reduced-motion` 自动降级。
  - **Three.js 3D 背景**：本地 vendor 的 three r128（不依赖 CDN/外网），固定背景粒子场 + 漂浮线框几何体 + 鼠标视差 + 自动 resize/pause；WebGL 不可用或减少动效时自动跳过。
  - **组件统一**：按钮（primary/ghost/danger/小号）、输入框/下拉、标签/胶囊、标签页、表格、滚动条、空状态/加载/错误提示统一为同一套玻璃深色风格；小字 `.text-sm` 也跟随字号缩放。
- **v1.1.1**（2026-12-19）详情页 UI 美化与布局调整：
  - 「股票知识库」卡片从页面底部整行移到**左栏 K 线走势正下方**，填掉原来左栏的大块空白；右栏保留决策卡与辅助数据；窄屏自动变成上下排列（决策卡优先）。
  - 知识库视觉升级：胶囊式标签页（带数量徽标）、公司资料 2 列字段卡、财务 6 张 KPI 卡（营收/净利/ROE/负债率/现金流/净利率）+ 紧凑表格（数值与同比上下排）、资金流 3 张汇总 KPI + 7 列紧凑表、公告/新闻可滚动列表（日期/来源左列、标题右列、hover 高亮）、官网可点击。
  - 详情页头部信息改为胶囊标签；卡片阴影、决策卡描边、图表高度微调；不影响任何数据与接口。
- **v1.1.0**（2026-12-19）：新增股票知识库：公司资料/财务摘要/公告/新闻/资金流五张表 + 详情页 5 标签页 + 「更新知识库」按钮 + 同步接口；LLM 提示词接入知识包（实测引用三季报与分红公告）；资金流东财失败时新浪兜底；`scripts/knowledge_sync.py`；新增知识库单测（28 项 pytest 全过）。
- **v1.0.0**（2026-12-19）：首个完整版本：自选股决策卡、规则打分、LLM 综合分析（DeepSeek 实测通过）、模拟交易、Vue 3 前端、25 项 pytest。
- **v1.0.1**（2026-12-19）体验修复：
  - 模拟交易页新增「刷新」按钮；账户切换时清空旧数据并显示加载态；**每 15 秒自动刷新**，页面重新获得焦点时也静默刷新；下单/跟随建议/建户后立即刷新账户、持仓、委托与净值曲线；显示最近刷新时间。
  - 自选总览：新增「刷新列表」按钮；**加入自选后自动拉取行情并生成首张决策卡**（含 LLM，若已配置），不再需要再点一次「立即更新」。
  - 空库/新机器引导：自选为空时可直接点「载入演示数据（虚构行情）」一键初始化。
  - 详情页：「仅规则分析」改名为「仅规则分析（不调 LLM）」，覆盖已有 LLM 结论前二次确认。
  - 前端缓存控制：入口/JS/CSS 加版本参数并返回 `Cache-Control: no-store`，避免更新后浏览器继续执行旧 `app.js`。
