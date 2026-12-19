/* 自选股决策小工具 · 前端（Vue 3 全局构建，免打包） */
const { createApp, ref, computed, onMounted, onBeforeUnmount, nextTick } = Vue;

async function request(path, options = {}) {
  const opts = { ...options, headers: { 'Content-Type': 'application/json', ...(options.headers || {}) } };
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error('无法连接后端服务：' + e.message);
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
  if (!res.ok) {
    let msg = res.statusText;
    if (data && data.detail) msg = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
    else if (data) msg = JSON.stringify(data);
    throw new Error(msg);
  }
  return data;
}

const api = {
  meta: () => request('/api/meta'),
  watchlist: () => request('/api/watchlist'),
  addWatch: (code, note = '') => request('/api/watchlist', { method: 'POST', body: JSON.stringify({ code, note }) }),
  removeWatch: (code) => request('/api/watchlist/' + encodeURIComponent(code), { method: 'DELETE' }),
  detail: (code) => request('/api/stocks/' + encodeURIComponent(code) + '/detail'),
  analyze: (code, body) => request('/api/stocks/' + encodeURIComponent(code) + '/analyze', { method: 'POST', body: JSON.stringify(body) }),
  knowledge: (code) => request('/api/stocks/' + encodeURIComponent(code) + '/knowledge'),
  syncKnowledge: (code) => request('/api/stocks/' + encodeURIComponent(code) + '/knowledge/sync', { method: 'POST', body: JSON.stringify({}) }),
  plugins: () => request('/api/plugins'),
  togglePlugin: (id, enabled) => request('/api/plugins/' + encodeURIComponent(id) + '/toggle', { method: 'POST', body: JSON.stringify({ enabled }) }),
  chatHistory: (code, skill) => request('/api/chat/' + encodeURIComponent(code) + '/history?skill=' + encodeURIComponent(skill)),
  chatAsk: (code, payload) => request('/api/chat/' + encodeURIComponent(code), { method: 'POST', body: JSON.stringify(payload) }),
  chatClear: (code, skill) => request('/api/chat/' + encodeURIComponent(code) + '?skill=' + encodeURIComponent(skill), { method: 'DELETE' }),
  mlModel: () => request('/api/ml/model'),
  runJobs: (use_llm = true) => request('/api/jobs/run', { method: 'POST', body: JSON.stringify({ use_llm }) }),
  logs: (limit = 30) => request('/api/jobs/logs?limit=' + limit),
  getLlmSettings: () => request('/api/settings/llm'),
  saveLlmSettings: (payload) => request('/api/settings/llm', { method: 'PUT', body: JSON.stringify(payload) }),
  seedDemo: () => request('/api/setup/demo', { method: 'POST', body: JSON.stringify({}) }),
  paperAccounts: () => request('/api/paper/accounts'),
  createPaper: (name, initial_cash) => request('/api/paper/accounts', { method: 'POST', body: JSON.stringify({ name, initial_cash }) }),
  paperDetail: (id) => request('/api/paper/accounts/' + id),
  placeOrder: (id, payload) => request('/api/paper/accounts/' + id + '/orders', { method: 'POST', body: JSON.stringify(payload) }),
  applySignal: (id, payload) => request('/api/paper/accounts/' + id + '/apply-signal', { method: 'POST', body: JSON.stringify(payload) }),
  deletePaper: (id) => request('/api/paper/accounts/' + id, { method: 'DELETE' }),
};

/* ============================================================
 * 自选总览
 * ============================================================ */
const Watchlist = {
  emits: ['open', 'updated'],
  setup(props, { emit }) {
    const items = ref([]);
    const loading = ref(false);
    const error = ref('');
    const message = ref('');
    const busy = ref('');
    const newCode = ref('');
    const newNote = ref('');

    async function load() {
      loading.value = true;
      try {
        items.value = (await api.watchlist()).items;
        error.value = '';
      } catch (e) { error.value = e.message; } finally { loading.value = false; }
    }
    async function refreshList() {
      busy.value = 'refresh'; error.value = '';
      try { await load(); emit('updated'); message.value = '列表已刷新。'; } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function seedDemo() {
      if (!window.confirm('将写入 5 只演示股票（虚构行情，名称带「演示·」），并把默认模拟账户的演示交易重置。继续？')) return;
      busy.value = 'seed'; error.value = ''; message.value = '正在载入演示数据（首次需要几秒）…';
      try {
        const r = await api.seedDemo();
        message.value = r.message || '演示数据已载入';
        await load(); emit('updated');
      } catch (e) { error.value = e.message; message.value = ''; } finally { busy.value = ''; }
    }
    async function add() {
      const code = newCode.value.trim();
      if (!code) return;
      busy.value = 'add'; error.value = ''; message.value = '';
      try {
        const r = await api.addWatch(code, newNote.value.trim());
        newCode.value = ''; newNote.value = '';
        await load(); emit('updated');
        message.value = r.code + ' ' + r.name + ' 已加入自选，正在拉取行情并生成首张决策卡（首次可能需要几十秒）…';
        try {
          const c = await api.analyze(r.code, { use_llm: true, refresh: true });
          if (c.llm_status === 'ok') {
            message.value = r.code + ' ' + r.name + '：规则「' + c.direction + '」+ LLM「' + c.llm_action + '」→ 最终建议「' + c.final_action + '」。';
          } else if (c.llm_status === 'not_configured') {
            message.value = r.code + ' ' + r.name + '：已生成决策卡（未配置 LLM，仅规则结论「' + c.final_action + '」）。';
          } else if (c.llm_status === 'error') {
            message.value = r.code + ' ' + r.name + '：已生成规则结论「' + c.final_action + '」（LLM 调用失败，已回退规则）。';
          } else {
            message.value = r.code + ' ' + r.name + '：决策卡已生成，建议「' + c.final_action + '」。';
          }
          await load(); emit('updated');
        } catch (e2) {
          error.value = '已加入自选，但拉取行情/分析失败：' + e2.message + '（可稍后点「立即更新」重试）';
        }
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function remove(code) {
      if (!window.confirm('从自选中移除 ' + code + '？（历史决策卡和行情仍保留在本地库）')) return;
      try { await api.removeWatch(code); await load(); emit('updated'); } catch (e) { error.value = e.message; }
    }
    async function runJobs() {
      busy.value = 'jobs'; error.value = ''; message.value = '正在同步行情、计算指标、生成决策卡（如已配置 LLM 会逐只做综合分析，可能需要 1–3 分钟）…';
      try {
        const r = await api.runJobs(true);
        if (r.ok) {
          message.value = '更新完成：' + r.counts.ok + '/' + r.counts.total + ' 只成功生成决策卡（' + (r.llm_enabled ? 'LLM 已启用' : '未配置 LLM，仅规则结论') + '）。';
        } else {
          const details = (r.results || []).filter(x => !x.ok).map(x => x.code + ': ' + (x.error || (x.warnings || []).join('; '))).join(' | ');
          error.value = (r.message || '部分股票更新失败') + (details ? '：' + details : '');
          message.value = '';
        }
        await load(); emit('updated');
      } catch (e) { error.value = e.message; message.value = ''; } finally { busy.value = ''; }
    }
    function actionClass(a) { return ['买入', '增持'].includes(a) ? 'buy' : (['卖出', '减持'].includes(a) ? 'sell' : 'neutral'); }
    function dirClass(d) { return d === '偏多' ? 'buy' : (d === '偏空' ? 'sell' : 'neutral'); }
    function pctClass(v) { return v > 0 ? 'up' : (v < 0 ? 'down' : 'muted'); }
    function fmt(v, d = 2) { return v === null || v === undefined ? '—' : Number(v).toFixed(d); }
    function fmtPct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%'; }
    function llmText(it) {
      if (!it.trade_date || it.total_score === null) return '未分析';
      if (it.llm_status === 'ok') return '已分析（' + it.llm_action + '）';
      if (it.llm_status === 'not_configured') return '未配置 LLM';
      if (it.llm_status === 'error') return 'LLM 失败';
      if (it.llm_status === 'skipped') return '仅规则';
      if (it.llm_status === 'skipped_insufficient_data') return '数据不足';
      return it.llm_status || '—';
    }
    onMounted(load);
    return { items, loading, error, message, busy, newCode, newNote, add, remove, runJobs, refreshList, seedDemo, actionClass, dirClass, pctClass, fmt, fmtPct, llmText, emit };
  },
  template: `
  <div class="page-head">
    <div>
      <h1>自选总览</h1>
      <p class="sub">自选股盘后决策卡：规则打分 + LLM 综合分析（配置 Key 后生效）→ 最终建议（买入 / 增持 / 持有 / 观望 / 减持 / 卖出）。</p>
    </div>
    <div class="form-row">
      <button class="btn" :disabled="busy === 'refresh'" @click="refreshList"><span v-if="busy === 'refresh'" class="spinner"></span>{{ busy === 'refresh' ? '刷新中…' : '刷新列表' }}</button>
      <button class="btn btn-primary" :disabled="busy === 'jobs' || busy === 'add' || busy === 'seed'" @click="runJobs">
        <span v-if="busy === 'jobs'" class="spinner"></span>{{ busy === 'jobs' ? '正在更新…' : '立即更新（拉行情 + 分析）' }}
      </button>
    </div>
  </div>

  <div v-if="error" class="banner error">{{ error }}</div>
  <div v-if="message" class="banner ok">{{ message }}</div>

  <div class="card">
    <div class="card-title">我的自选 <span class="hint">点击一行查看 K 线图与完整决策卡</span></div>
    <div class="form-row" style="margin-bottom: 12px">
      <input v-model="newCode" type="text" placeholder="股票代码，如 600519" style="width: 180px" @keyup.enter="add" />
      <input v-model="newNote" type="text" placeholder="备注（可选）" style="flex: 1; min-width: 140px" @keyup.enter="add" />
      <button class="btn" :disabled="busy === 'add'" @click="add"><span v-if="busy === 'add'" class="spinner"></span>{{ busy === 'add' ? '正在拉行情/分析…' : '加入自选' }}</button>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>代码 / 名称</th><th style="text-align:right">现价</th><th style="text-align:right">涨跌幅</th>
            <th style="text-align:right">综合分</th><th>规则倾向</th><th>最终建议</th><th>置信度</th><th style="text-align:right" title="LightGBM 预测未来20日超额收益的横截面分位（0-100，越高越靠前）">模型分位</th><th>LLM 分析</th><th>主要风险</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="it in items" :key="it.code" class="clickable" @click="emit('open', it.code)">
            <td class="code-cell">{{ it.code }}<small>{{ it.name }}<span v-if="it.note"> · {{ it.note }}</span></small></td>
            <td class="mono" style="text-align:right">{{ fmt(it.price) }}</td>
            <td class="mono" style="text-align:right" :class="pctClass(it.pct_chg)">{{ fmtPct(it.pct_chg) }}</td>
            <td class="mono" style="text-align:right">{{ it.total_score === null ? '—' : fmt(it.total_score, 1) }}</td>
            <td><span v-if="it.direction" class="tag" :class="dirClass(it.direction)">{{ it.direction }}</span><span v-else class="tag muted">未分析</span></td>
            <td><span v-if="it.final_action" class="tag" :class="actionClass(it.final_action)">{{ it.final_action }}</span><span v-else class="tag muted">—</span></td>
            <td>{{ it.llm_status === 'ok' ? (it.final_confidence || '—') : (it.confidence || '—') }}</td>
            <td class="mono" style="text-align:right">
              <template v-if="it.ml_percentile !== undefined && it.ml_percentile !== null">
                <span :class="it.ml_percentile >= 70 ? 'up' : (it.ml_percentile <= 30 ? 'down' : '')">{{ fmt(it.ml_percentile, 0) }}<small class="muted"> 分位</small></span>
                <div class="text-sm muted">#{{ it.ml_rank }}/{{ it.ml_universe }}<span v-if="it.ml_weak" class="warn" title="样本外 RankIC 弱/为负，仅作研究参考，不作买卖依据"> · 弱</span></div>
              </template>
              <span v-else class="muted">—</span>
            </td>
            <td :class="it.llm_status === 'ok' ? '' : 'muted'">{{ llmText(it) }}</td>
            <td class="muted text-sm" style="max-width: 240px">{{ it.main_risk || '—' }}</td>
            <td><button class="btn btn-sm btn-danger" @click.stop="remove(it.code)">移除</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="!loading && items.length === 0" class="empty">
      <div>还没有自选股。输入代码加入，例如 600519、000001、300001、300750；加入后会自动拉取行情并生成首张决策卡。</div>
      <div style="margin-top: 12px; justify-content: center" class="form-row">
        <button class="btn btn-primary" :disabled="busy === 'seed'" @click="seedDemo"><span v-if="busy === 'seed'" class="spinner"></span>{{ busy === 'seed' ? '正在载入…' : '载入演示数据（虚构行情）' }}</button>
      </div>
      <div class="hint" style="margin-top: 10px">演示数据用于离线预览界面与模拟交易；真实行情请加入真实代码（如 600519、000001、300750）。也可在终端运行 <code>python scripts/backfill.py --codes 600519,000001,300750</code>。</div>
    </div>
    <div v-if="loading" class="empty">加载中…</div>
  </div>`
};

/* ============================================================
 * 个股详情
 * ============================================================ */
const StockDetail = {
  props: { code: { type: String, required: true } },
  emits: ['back', 'updated'],
  setup(props, { emit }) {
    const data = ref(null);
    const loading = ref(true);
    const error = ref('');
    const message = ref('');
    const busy = ref('');
    const chartEl = ref(null);
    let chart = null;
    const knowledge = ref(null);
    const kTab = ref('profile');
    const kTabs = [
      { key: 'profile', label: '公司概况' },
      { key: 'financials', label: '财务摘要' },
      { key: 'moneyflow', label: '资金流' },
      { key: 'announcements', label: '公告' },
      { key: 'news', label: '新闻' }
    ];
    const kLoading = ref(false);
    const kBusy = ref(false);
    const kError = ref('');
    const finLatest = computed(() => (knowledge.value && knowledge.value.financials && knowledge.value.financials[0]) || {});

    function tabCount(key) {
      const k = knowledge.value;
      if (!k) return null;
      const c = k.counts || {};
      if (key === 'profile') return c.has_profile ? 1 : 0;
      if (key === 'financials') return c.financials || 0;
      if (key === 'moneyflow') return c.money_flow_days || 0;
      if (key === 'announcements') return c.announcements || 0;
      if (key === 'news') return c.news || 0;
      return null;
    }
    function websiteHref(w) {
      const s = String(w || '').trim();
      return /^https?:\/\//i.test(s) ? s : 'http://' + s;
    }

    function resizeChart() { if (chart) chart.resize(); }

    function renderChart() {
      if (!chartEl.value || !data.value) return;
      if (!chart) chart = echarts.init(chartEl.value);
      const hist = data.value.history || [];
      const fs = currentFontScale();
      const dates = hist.map(r => r.trade_date);
      const kline = hist.map(r => [r.open, r.close, r.low, r.high]);
      const vol = hist.map(r => ({ value: r.volume, itemStyle: { color: r.close >= r.open ? '#f6465d' : '#0ecb81' } }));
      const macd = hist.map(r => ({ value: r.macd, itemStyle: { color: (r.macd || 0) >= 0 ? '#f6465d' : '#0ecb81' } }));
      const line = (key) => hist.map(r => r[key]);
      const zoomStart = Math.max(0, 100 - (110 / Math.max(dates.length, 1)) * 100);
      const option = {
        backgroundColor: 'transparent', animation: false,
        legend: { top: 0, left: 8, data: ['MA5', 'MA10', 'MA20', 'MA60'], textStyle: { color: '#8ea2c0', fontSize: Math.round(11 * fs) }, itemWidth: 14, itemHeight: 8 },
        tooltip: { trigger: 'axis', axisPointer: { type: 'cross', lineStyle: { color: '#4a6388' } }, backgroundColor: '#0f1728', borderColor: '#223250', textStyle: { color: '#e7eefb', fontSize: Math.round(12 * fs) } },
        axisPointer: { link: [{ xAxisIndex: 'all' }] },
        grid: [ { left: 58, right: 20, top: 32, height: '52%' }, { left: 58, right: 20, top: '64%', height: '12%' }, { left: 58, right: 20, top: '80%', height: '13%' } ],
        xAxis: [
          { type: 'category', gridIndex: 0, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: '#223250' } }, axisLabel: { show: false }, axisTick: { show: false }, splitLine: { show: false } },
          { type: 'category', gridIndex: 1, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: '#223250' } }, axisLabel: { show: false }, axisTick: { show: false }, splitLine: { show: false } },
          { type: 'category', gridIndex: 2, data: dates, boundaryGap: true, axisLine: { lineStyle: { color: '#223250' } }, axisLabel: { color: '#8ea2c0', fontSize: Math.round(10 * fs) }, axisTick: { show: false }, splitLine: { show: false } }
        ],
        yAxis: [
          { scale: true, gridIndex: 0, splitNumber: 4, axisLabel: { color: '#8ea2c0', fontSize: Math.round(10 * fs) }, axisLine: { show: false }, axisTick: { show: false }, splitLine: { lineStyle: { color: 'rgba(34,50,80,0.6)' } } },
          { scale: true, gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, axisLine: { show: false }, axisTick: { show: false }, splitLine: { show: false } },
          { scale: true, gridIndex: 2, splitNumber: 2, axisLabel: { show: false }, axisLine: { show: false }, axisTick: { show: false }, splitLine: { show: false } }
        ],
        dataZoom: [ { type: 'inside', xAxisIndex: [0, 1, 2], start: zoomStart, end: 100 } ],
        series: [
          { name: 'K线', type: 'candlestick', xAxisIndex: 0, yAxisIndex: 0, data: kline, itemStyle: { color: '#f6465d', color0: '#0ecb81', borderColor: '#f6465d', borderColor0: '#0ecb81' } },
          { name: 'MA5', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: line('ma5'), showSymbol: false, lineStyle: { width: 1.1, color: '#ffd166' } },
          { name: 'MA10', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: line('ma10'), showSymbol: false, lineStyle: { width: 1.1, color: '#6fb7ff' } },
          { name: 'MA20', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: line('ma20'), showSymbol: false, lineStyle: { width: 1.3, color: '#c58fff' } },
          { name: 'MA60', type: 'line', xAxisIndex: 0, yAxisIndex: 0, data: line('ma60'), showSymbol: false, lineStyle: { width: 1.3, color: '#4ff0b7' } },
          { name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: vol, barWidth: '62%' },
          { name: 'MACD', type: 'bar', xAxisIndex: 2, yAxisIndex: 2, data: macd, barWidth: '62%' },
          { name: 'DIF', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: line('dif'), showSymbol: false, lineStyle: { width: 1, color: '#ffd166' } },
          { name: 'DEA', type: 'line', xAxisIndex: 2, yAxisIndex: 2, data: line('dea'), showSymbol: false, lineStyle: { width: 1, color: '#6fb7ff' } }
        ]
      };
      chart.setOption(option, true);
    }

    async function load(showSpinner = true) {
      if (showSpinner) loading.value = true;
      try {
        data.value = await api.detail(props.code);
        error.value = '';
        await nextTick(); renderChart();
      } catch (e) { error.value = e.message; } finally { loading.value = false; }
    }

    async function loadKnowledge(showSpinner = true) {
      if (showSpinner) kLoading.value = true;
      try {
        knowledge.value = await api.knowledge(props.code);
        kError.value = '';
      } catch (e) { kError.value = e.message; } finally { kLoading.value = false; }
    }

    async function syncKnowledge() {
      kBusy.value = true; kError.value = ''; message.value = '正在同步知识库（公司资料/财务/公告/新闻/资金流，约 10~30 秒，个别数据源失败会自动跳过）…';
      try {
        const r = await api.syncKnowledge(props.code);
        if (r.knowledge) knowledge.value = r.knowledge;
        const res = r.result || {};
        if (res.skipped) {
          message.value = res.message || '演示数据不联网同步知识库。';
        } else {
          let m = '知识库已更新：财务 ' + (res.financial || 0) + ' 期、公告 ' + (res.announcements || 0) + ' 条、新闻 ' + (res.news || 0) + ' 条、资金流 ' + (res.moneyflow || 0) + ' 天';
          if (res.errors && res.errors.length) m += '（部分未取到：' + res.errors.slice(0, 2).join('；').slice(0, 160) + '）';
          message.value = m;
        }
        emit('updated');
      } catch (e) { error.value = e.message; message.value = ''; } finally { kBusy.value = false; }
    }

    async function analyze(useLlm) {
      if (!useLlm && data.value && data.value.card && data.value.card.llm_status === 'ok') {
        if (!window.confirm('「仅规则分析」会重新生成决策卡并覆盖当前的 LLM 分析结果，确定继续？')) return;
      }
      busy.value = useLlm ? 'llm' : 'rule';
      error.value = ''; message.value = useLlm ? '正在刷新行情并调用 LLM 做综合分析（可能需要 10~30 秒）…' : '正在刷新行情并重新计算规则决策卡…';
      try {
        const c = await api.analyze(props.code, { use_llm: useLlm, refresh: true });
        if (useLlm && c.llm_status === 'not_configured') {
          message.value = '未配置 LLM API Key：已按规则重新生成决策卡。请到「系统 / 日志」页填写 Key 后再试含 LLM 的分析。';
        } else if (useLlm && c.llm_status === 'error') {
          message.value = 'LLM 调用失败，已回退为规则结论：' + (c.llm_error || '未知错误');
        } else if (useLlm && c.llm_status === 'ok') {
          message.value = '分析完成：规则「' + c.direction + '」+ LLM「' + c.llm_action + '」→ 最终建议「' + c.final_action + '」';
        } else {
          message.value = '分析完成：' + c.direction + ' ' + c.total_score + ' 分 → 建议「' + c.final_action + '」（仅规则）';
        }
        await load(false); await loadKnowledge(false); emit('updated');
      } catch (e) { error.value = e.message; message.value = ''; } finally { busy.value = ''; }
    }

    function actionClass(a) { return ['买入', '增持'].includes(a) ? 'buy' : (['卖出', '减持'].includes(a) ? 'sell' : 'neutral'); }
    function scoreClass(d) { return d === '偏多' ? 'bull' : (d === '偏空' ? 'bear' : 'neutral'); }
    function pctClass(v) { return v > 0 ? 'up' : (v < 0 ? 'down' : 'muted'); }
    function fmt(v, d = 2) { return v === null || v === undefined ? '—' : Number(v).toFixed(d); }
    function fmtPct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%'; }
    function fmtAmount(v) {
      if (v === null || v === undefined) return '—';
      if (Math.abs(v) >= 1e8) return (v / 1e8).toFixed(2) + ' 亿';
      if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(2) + ' 万';
      return String(v);
    }
    function fmtYi(v) { return v === null || v === undefined ? '—' : (Number(v) / 1e8).toFixed(2); }
    function fmtMoney(v) {
      if (v === null || v === undefined) return '—';
      const n = Number(v); const sign = n > 0 ? '+' : '';
      if (Math.abs(n) >= 1e8) return sign + (n / 1e8).toFixed(2) + ' 亿';
      if (Math.abs(n) >= 1e4) return sign + (n / 1e4).toFixed(0) + ' 万';
      return sign + n.toFixed(0);
    }
    function llmSummary(card) {
      if (!card) return '';
      if (card.llm_status === 'not_configured') return '未配置 LLM：当前仅显示规则结论。到「系统 / 日志」页填入 API Key 后，重新点击「重新分析（含 LLM）」即可获得综合分析。';
      if (card.llm_status === 'error') return 'LLM 调用失败，已回退规则结论：' + (card.llm_error || '');
      if (card.llm_status === 'skipped_insufficient_data') return '数据不足 60 个交易日，暂不调用 LLM。';
      return '本次仅使用规则分析（未调用 LLM）。';
    }

    onMounted(() => { window.addEventListener('resize', resizeChart); load(); loadKnowledge(); });
    onBeforeUnmount(() => { window.removeEventListener('resize', resizeChart); if (chart) { chart.dispose(); chart = null; } });
    return { data, loading, error, message, busy, chartEl, knowledge, kTab, kTabs, kLoading, kBusy, kError, finLatest, tabCount, websiteHref, load, loadKnowledge, syncKnowledge, analyze, actionClass, scoreClass, pctClass, fmt, fmtPct, fmtAmount, fmtYi, fmtMoney, llmSummary, emit };
  },
  template: `
  <div class="page-head detail-head">
    <div>
      <button class="btn btn-sm btn-ghost" @click="emit('back')">← 返回自选</button>
      <h1 style="margin-top: 8px">{{ data && data.basic ? data.basic.name : code }} <span class="muted code-inline">{{ code }}</span></h1>
      <p v-if="data" class="sub detail-sub">
        <span class="pill">{{ data.basic.industry || '行业未知' }}</span>
        <span>最新价 <b class="mono" :class="pctClass(data.quote.pct_chg)">{{ fmt(data.quote.close) }}</b></span>
        <span class="mono" :class="pctClass(data.quote.pct_chg)">{{ fmtPct(data.quote.pct_chg) }}</span>
        <span class="pill muted">数据日期 {{ data.quote.trade_date }}</span>
        <span v-if="data.benchmark" class="pill muted">沪深300 <span class="mono" :class="pctClass(data.benchmark.pct_chg)">{{ fmt(data.benchmark.close) }} {{ fmtPct(data.benchmark.pct_chg) }}</span></span>
      </p>
    </div>
    <div class="form-row">
      <button class="btn btn-primary" :disabled="!!busy" @click="analyze(true)"><span v-if="busy === 'llm'" class="spinner"></span>{{ busy === 'llm' ? 'LLM 分析中…' : '重新分析（含 LLM）' }}</button>
      <button class="btn" :disabled="!!busy" @click="analyze(false)"><span v-if="busy === 'rule'" class="spinner"></span>{{ busy === 'rule' ? '计算中…' : '仅规则分析（不调 LLM）' }}</button>
    </div>
  </div>

  <div v-if="error" class="banner error">{{ error }}</div>
  <div v-if="message" class="banner ok">{{ message }}</div>
  <div v-if="loading && !data" class="card empty">加载中…</div>

  <template v-else-if="data">
    <div class="grid-2 detail-grid">
      <div class="detail-main">
        <div class="card chart-card">
          <div class="card-title">K 线走势 <span class="hint">前复权 · 最近 {{ data.history.length }} 个交易日 · 滚轮/拖动缩放</span></div>
          <div ref="chartEl" class="chart"></div>
        </div>

        <div class="card kn-card">
          <div class="kn-head">
            <div class="kn-head-main">
              <div class="kn-title">股票知识库 <span class="kn-badge">本地 SQLite</span></div>
              <div class="kn-sub">公司资料 · 财务 · 资金流 · 公告 · 新闻，自动作为规则与 LLM 分析的证据来源</div>
            </div>
            <button class="btn btn-sm kn-sync-btn" :disabled="kBusy || !!busy" @click="syncKnowledge"><span v-if="kBusy" class="spinner"></span>{{ kBusy ? '同步中…' : '↻ 更新知识库' }}</button>
          </div>
          <div v-if="kError" class="banner error">{{ kError }}</div>
          <div v-if="knowledge && knowledge.is_demo" class="kn-demo">这是演示股票（虚构行情），不联网拉取真实公告/财务/新闻/资金流。</div>
          <div class="kn-tabs">
            <button v-for="t in kTabs" :key="t.key" class="kn-tab" :class="{ active: kTab === t.key }" @click="kTab = t.key">
              {{ t.label }}<span v-if="tabCount(t.key) !== null" class="kn-count">{{ tabCount(t.key) }}</span>
            </button>
          </div>
          <div v-if="kLoading && !knowledge" class="kn-empty">加载知识库…</div>
          <template v-else-if="knowledge">
            <div v-if="kTab === 'profile'">
              <template v-if="knowledge.profile">
                <div class="kn-profile-grid">
                  <div class="kn-field"><div class="kn-label">公司全称</div><div class="kn-value">{{ knowledge.profile.full_name || knowledge.profile.name || '—' }}</div></div>
                  <div class="kn-field"><div class="kn-label">所属行业</div><div class="kn-value">{{ knowledge.profile.industry || '—' }}</div></div>
                  <div class="kn-field"><div class="kn-label">上市日期</div><div class="kn-value mono">{{ knowledge.profile.listing_date || '—' }}</div></div>
                  <div class="kn-field"><div class="kn-label">官方网站</div><div class="kn-value"><a v-if="knowledge.profile.website" :href="websiteHref(knowledge.profile.website)" target="_blank" rel="noopener">{{ knowledge.profile.website }}</a><span v-else>—</span></div></div>
                </div>
                <div class="kn-block" v-if="knowledge.profile.main_business"><div class="kn-label">主营业务</div><div class="kn-text">{{ knowledge.profile.main_business }}</div></div>
                <div class="kn-block" v-if="knowledge.profile.business_scope"><div class="kn-label">经营范围</div><div class="kn-text kn-scroll">{{ knowledge.profile.business_scope }}</div></div>
                <div class="kn-block" v-if="knowledge.profile.intro"><div class="kn-label">机构简介</div><div class="kn-text kn-scroll">{{ knowledge.profile.intro }}</div></div>
              </template>
              <div v-else class="kn-empty">暂无公司资料。点右上角「更新知识库」从公开数据源拉取（约 10~30 秒）。</div>
            </div>

            <div v-else-if="kTab === 'financials'">
              <template v-if="knowledge.financials && knowledge.financials.length">
                <div class="kn-kpi-grid">
                  <div class="kn-kpi"><div class="kn-kpi-label">营业总收入</div><div class="kn-kpi-val">{{ fmtYi(finLatest.revenue) }}<small>亿</small></div><div class="kn-kpi-sub"><span :class="pctClass(finLatest.revenue_yoy)">{{ fmtPct(finLatest.revenue_yoy) }}</span> 同比</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">归母净利润</div><div class="kn-kpi-val">{{ fmtYi(finLatest.net_profit) }}<small>亿</small></div><div class="kn-kpi-sub"><span :class="pctClass(finLatest.net_profit_yoy)">{{ fmtPct(finLatest.net_profit_yoy) }}</span> 同比</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">ROE</div><div class="kn-kpi-val">{{ fmt(finLatest.roe) }}<small>%</small></div><div class="kn-kpi-sub">毛利率 {{ fmt(finLatest.gross_margin) }}%</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">资产负债率</div><div class="kn-kpi-val">{{ fmt(finLatest.debt_ratio) }}<small>%</small></div><div class="kn-kpi-sub">报告期 {{ finLatest.report_date }}</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">经营现金流</div><div class="kn-kpi-val">{{ fmtYi(finLatest.ocf) }}<small>亿</small></div><div class="kn-kpi-sub">基本 EPS {{ fmt(finLatest.eps) }}</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">销售净利率</div><div class="kn-kpi-val">{{ fmt(finLatest.net_margin) }}<small>%</small></div><div class="kn-kpi-sub">{{ knowledge.financials.length }} 期财务摘要</div></div>
                </div>
                <div class="table-wrap kn-table-wrap">
                  <table class="kn-table">
                    <thead><tr><th>报告期</th><th>营业总收入(亿) / 同比</th><th>归母净利润(亿) / 同比</th><th>ROE</th><th>毛利率</th><th>资产负债率</th><th>经营现金流(亿)</th></tr></thead>
                    <tbody>
                      <tr v-for="f in knowledge.financials" :key="f.report_date">
                        <td class="mono">{{ f.report_date }}</td>
                        <td class="mono"><div class="kn-cell-main">{{ fmtYi(f.revenue) }}</div><div class="kn-cell-sub" :class="pctClass(f.revenue_yoy)">{{ fmtPct(f.revenue_yoy) }}</div></td>
                        <td class="mono"><div class="kn-cell-main">{{ fmtYi(f.net_profit) }}</div><div class="kn-cell-sub" :class="pctClass(f.net_profit_yoy)">{{ fmtPct(f.net_profit_yoy) }}</div></td>
                        <td class="mono">{{ fmt(f.roe) }}%</td>
                        <td class="mono">{{ fmt(f.gross_margin) }}%</td>
                        <td class="mono">{{ fmt(f.debt_ratio) }}%</td>
                        <td class="mono">{{ fmtYi(f.ocf) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div class="kn-foot">数据来源：财务摘要（新浪/akshare）；报告期口径（一季报/中报/三季报为年初至报告期末累计），未含公告日期；最新期 {{ finLatest.report_date }}。</div>
              </template>
              <div v-else class="kn-empty">暂无财务数据，点「更新知识库」拉取。</div>
            </div>

            <div v-else-if="kTab === 'moneyflow'">
              <template v-if="knowledge.money_flow && knowledge.money_flow.recent && knowledge.money_flow.recent.length">
                <div class="kn-kpi-grid kn-kpi-3">
                  <div class="kn-kpi"><div class="kn-kpi-label">近 5 日主力净流入</div><div class="kn-kpi-val" :class="pctClass(knowledge.money_flow.summary.main_net_5d)">{{ fmtMoney(knowledge.money_flow.summary.main_net_5d) }}</div><div class="kn-kpi-sub">超大单 + 大单口径</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">近 20 日主力净流入</div><div class="kn-kpi-val" :class="pctClass(knowledge.money_flow.summary.main_net_20d)">{{ fmtMoney(knowledge.money_flow.summary.main_net_20d) }}</div><div class="kn-kpi-sub">主力 = 超大单 + 大单</div></div>
                  <div class="kn-kpi"><div class="kn-kpi-label">最新交易日主力净占比</div><div class="kn-kpi-val">{{ fmt(knowledge.money_flow.summary.main_net_pct_latest) }}<small>%</small></div><div class="kn-kpi-sub">{{ knowledge.money_flow.summary.latest_date }} · 净额 {{ fmtMoney(knowledge.money_flow.summary.main_net_latest) }}</div></div>
                </div>
                <div class="table-wrap kn-table-wrap">
                  <table class="kn-table">
                    <thead><tr><th>交易日</th><th>收盘</th><th>涨跌%</th><th>主力净额</th><th>主力净占比</th><th>超大单</th><th>大单</th></tr></thead>
                    <tbody>
                      <tr v-for="m in knowledge.money_flow.recent.slice(0, 15)" :key="m.trade_date">
                        <td class="mono">{{ m.trade_date }}</td>
                        <td class="mono">{{ fmt(m.close) }}</td>
                        <td class="mono" :class="pctClass(m.pct_chg)">{{ fmtPct(m.pct_chg) }}</td>
                        <td class="mono" :class="pctClass(m.main_net)">{{ fmtMoney(m.main_net) }}</td>
                        <td class="mono">{{ fmt(m.main_net_pct) }}%</td>
                        <td class="mono">{{ fmtMoney(m.super_large_net) }}</td>
                        <td class="mono">{{ fmtMoney(m.large_net) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div class="kn-foot">数据来源：东方财富资金流（近 120 个交易日，展示最近 15 天）；东财不可用时自动回退新浪口径（仅主力净额/占比，超大单/大单显示 —）。</div>
              </template>
              <div v-else class="kn-empty">暂无资金流数据。点「更新知识库」拉取；若数据源限流，稍后再同步即可。</div>
            </div>

            <div v-else-if="kTab === 'announcements'">
              <ul v-if="knowledge.announcements && knowledge.announcements.length" class="kn-list">
                <li v-for="a in knowledge.announcements.slice(0, 20)" :key="a.id">
                  <span class="meta mono">{{ (a.publish_time || '').slice(0, 10) }}</span>
                  <a v-if="a.url" :href="a.url" target="_blank" rel="noopener">{{ a.title }}</a><span v-else>{{ a.title }}</span>
                </li>
              </ul>
              <div v-else class="kn-empty">暂无公告。点「更新知识库」从巨潮资讯拉取最近一年公告。</div>
            </div>

            <div v-else-if="kTab === 'news'">
              <ul v-if="knowledge.news && knowledge.news.length" class="kn-list">
                <li v-for="n in knowledge.news.slice(0, 20)" :key="n.id">
                  <span class="meta"><span class="mono">{{ (n.published_at || '').slice(0, 10) }}</span><small>{{ n.source || '—' }}</small></span>
                  <a v-if="n.url" :href="n.url" target="_blank" rel="noopener">{{ n.title }}</a><span v-else>{{ n.title }}</span>
                </li>
              </ul>
              <div v-else class="kn-empty">暂无新闻。点「更新知识库」从东方财富拉取最近个股新闻。</div>
            </div>

            <div class="kn-foot">知识库为盘后辅助资料：公告/新闻按发布时间过滤，财务按报告期；LLM 分析会自动读取这份本地知识包。仅供参考，不构成投资建议。</div>
          </template>
        </div>
      </div>

      <div class="detail-side">
        <div class="card decision-card" v-if="data.card">
          <div class="card-title">决策卡 <span class="hint">{{ data.card.data_as_of }} · 规则 {{ data.card.rule_version }}</span></div>
          <div class="score-row">
            <div class="score-circle" :class="scoreClass(data.card.direction)">{{ data.card.total_score === null ? '—' : Number(data.card.total_score).toFixed(0) }}</div>
            <div>
              <div class="action-big" :class="actionClass(data.card.final_action)">{{ data.card.final_action }}</div>
              <div class="hint">最终建议 · 置信度 {{ data.card.final_confidence }}</div>
              <div class="hint">规则倾向：{{ data.card.direction }} <span v-if="data.card.total_score !== null">（{{ data.card.total_score }} 分 / 置信度 {{ data.card.confidence }}）</span></div>
            </div>
          </div>

          <div style="margin-top: 12px">
            <div v-for="(v, k) in (data.card.sub_scores || {})" :key="k" class="sub-score">
              <span class="lbl">{{ k }}</span>
              <div class="bar"><div class="fill" :style="{ width: Math.max(0, Math.min(100, v)) + '%' }"></div></div>
              <span class="val mono">{{ Number(v).toFixed(0) }}</span>
            </div>
          </div>

          <div style="margin-top: 12px" class="banner">{{ data.card.fusion_note || '' }}</div>

          <div style="margin-top: 12px">
            <div style="font-weight: 650; margin-bottom: 6px">LLM 综合分析
              <span v-if="data.card.llm_status === 'ok'" class="tag blue" style="margin-left: 6px">{{ data.card.llm_action }} · {{ data.card.llm_confidence }}</span>
              <span v-else class="tag muted" style="margin-left: 6px">{{ data.card.llm_status }}</span>
            </div>
            <template v-if="data.card.llm_status === 'ok'">
              <div class="hint" style="margin-bottom: 6px">模型：{{ data.card.llm_model || '—' }}</div>
              <p style="margin-bottom: 8px">{{ data.card.llm_summary }}</p>
              <div v-if="(data.card.llm_reasons || []).length" style="margin-bottom: 6px">
                <div class="hint" style="margin-bottom: 2px">支持理由</div>
                <ul class="list plus"><li v-for="(r, i) in data.card.llm_reasons" :key="i">{{ r }}</li></ul>
              </div>
              <div v-if="(data.card.llm_risks || []).length">
                <div class="hint" style="margin-bottom: 2px">风险提示</div>
                <ul class="list minus"><li v-for="(r, i) in data.card.llm_risks" :key="i">{{ r }}</li></ul>
              </div>
            </template>
            <div v-else class="hint">{{ llmSummary(data.card) }}</div>
          </div>

          <hr />

          <div class="grid-2col">
            <div>
              <div class="hint" style="margin-bottom: 4px">规则：看多理由</div>
              <ul v-if="(data.card.reasons || []).length" class="list plus"><li v-for="(r, i) in data.card.reasons" :key="i">{{ r }}</li></ul>
              <div v-else class="hint">暂无明确看多信号</div>
            </div>
            <div>
              <div class="hint" style="margin-bottom: 4px">规则：看空理由 / 风险</div>
              <ul v-if="(data.card.risks || []).length" class="list minus"><li v-for="(r, i) in data.card.risks" :key="i">{{ r }}</li></ul>
              <div v-else class="hint">暂无明确看空信号</div>
            </div>
          </div>

          <div style="margin-top: 12px">
            <div class="hint" style="margin-bottom: 4px">关键价位（前复权）</div>
            <div class="form-row">
              <span class="tag sell">支撑 {{ fmt(data.card.key_levels.support) }}</span>
              <span class="tag buy">压力 {{ fmt(data.card.key_levels.resistance) }}</span>
              <span class="tag muted">MA20 {{ fmt(data.card.key_levels.ma20) }}</span>
              <span class="tag muted">MA60 {{ fmt(data.card.key_levels.ma60) }}</span>
              <span class="tag muted">60日高 {{ fmt(data.card.key_levels.high60) }}</span>
              <span class="tag muted">60日低 {{ fmt(data.card.key_levels.low60) }}</span>
            </div>
          </div>

          <div style="margin-top: 12px">
            <div class="kv"><span class="k">操作建议</span><span>{{ data.card.action_hint }}</span></div>
            <div class="kv"><span class="k">失效条件</span><span>{{ data.card.invalidate_if }}</span></div>
            <div class="kv"><span class="k">规则版本</span><span>{{ data.card.rule_version }} · 生成于 {{ data.card.created_at }}</span></div>
          </div>
        </div>

        <div class="card" v-else>
          <div class="card-title">决策卡</div>
          <div class="empty">该股票还没有决策卡。<br />点击右上角「重新分析（含 LLM）」或「仅规则分析」生成。</div>
        </div>

        <div class="card" v-if="data.valuation || data.benchmark">
          <div class="card-title">辅助数据</div>
          <div v-if="data.valuation" class="kv"><span class="k">估值</span><span>PE(TTM) {{ fmt(data.valuation.pe_ttm) }}（近一年 {{ fmt(data.valuation.pe_percentile, 0) }}% 分位） · PB {{ fmt(data.valuation.pb) }}（近一年 {{ fmt(data.valuation.pb_percentile, 0) }}% 分位）</span></div>
          <div v-if="data.benchmark" class="kv"><span class="k">市场环境</span><span>沪深300 {{ fmt(data.benchmark.close) }}（{{ fmtPct(data.benchmark.pct_chg) }}）</span></div>
          <div v-if="data.ml" class="kv"><span class="k">LightGBM</span><span>模型分位 <b class="mono">{{ fmt(data.ml.percentile, 0) }}%</b> · 排名 #{{ data.ml.rank }}/{{ data.ml.universe }} · {{ data.ml.trade_date }} <span class="hint">（{{ data.ml.model_version }}，v3 量价+估值+资金流+财务 研究版）</span>
            <span v-if="data.ml.model_trust === 'weak'" class="warn"> ⚠ 样本外 RankIC {{ fmt(data.ml.model_test_rank_ic, 2) }}、回测超额 {{ fmtPct(data.ml.model_test_excess === null || data.ml.model_test_excess === undefined ? null : data.ml.model_test_excess * 100) }}（{{ data.ml.model_test_periods }} 期），预测力弱，暂不作买卖依据。</span></span></div>
          <div v-if="data.quote" class="kv"><span class="k">当日行情</span><span>开 {{ fmt(data.quote.open) }} 高 {{ fmt(data.quote.high) }} 低 {{ fmt(data.quote.low) }} 收 {{ fmt(data.quote.close) }} · 换手 {{ fmt(data.quote.turnover_rate) }}% · 成交额 {{ fmtAmount(data.quote.amount) }}</span></div>
        </div>
      </div>
    </div>
  </template>`
};

/* ============================================================
 * 模拟交易
 * ============================================================ */
const Paper = {
  setup() {
    const accounts = ref([]);
    const activeId = ref(null);
    const detail = ref(null);
    const loading = ref(false);
    const error = ref('');
    const message = ref('');
    const busy = ref('');
    const equityEl = ref(null);
    const lastUpdated = ref('');
    let chart = null;
    let pollTimer = null;

    const createForm = ref({ name: '', initial_cash: 100000 });
    const orderForm = ref({ code: '', side: 'BUY', qty: 100, trade_date: '', note: '' });
    const signalCode = ref('');
    const ratio = ref(0.2);

    function resizeChart() { if (chart) chart.resize(); }

    function renderChart() {
      if (!equityEl.value) return;
      const eq = (detail.value && detail.value.equity) || [];
      if (!chart) chart = echarts.init(equityEl.value);
      const dates = eq.map(p => p.date);
      const option = {
        backgroundColor: 'transparent', animation: false,
        tooltip: { trigger: 'axis', backgroundColor: '#0f1728', borderColor: '#223250', textStyle: { color: '#e7eefb', fontSize: 12 } },
        legend: { top: 0, textStyle: { color: '#8ea2c0', fontSize: 11 }, data: ['模拟账户净值', '沪深300（同起点）'] },
        grid: { left: 64, right: 22, top: 34, bottom: 38 },
        xAxis: { type: 'category', data: dates, boundaryGap: false, axisLine: { lineStyle: { color: '#223250' } }, axisLabel: { color: '#8ea2c0', fontSize: 10 }, axisTick: { show: false } },
        yAxis: { type: 'value', scale: true, axisLabel: { color: '#8ea2c0', fontSize: 10, formatter: v => Number(v).toFixed(0) }, splitLine: { lineStyle: { color: 'rgba(34,50,80,0.6)' } }, axisLine: { show: false }, axisTick: { show: false } },
        series: [
          { name: '模拟账户净值', type: 'line', data: eq.map(p => p.equity), showSymbol: false, smooth: false, lineStyle: { width: 2, color: '#4f8cff' }, areaStyle: { color: 'rgba(79,140,255,0.10)' } },
          { name: '沪深300（同起点）', type: 'line', data: eq.map(p => p.benchmark), showSymbol: false, smooth: false, connectNulls: true, lineStyle: { width: 1.4, color: '#8ea2c0', type: 'dashed' } }
        ]
      };
      chart.setOption(option, true);
    }

    async function loadAccounts(keepActive = true) {
      try {
        accounts.value = (await api.paperAccounts()).items;
        if (!keepActive || !accounts.value.find(a => a.id === activeId.value)) {
          activeId.value = accounts.value.length ? accounts.value[0].id : null;
        }
        if (activeId.value) await loadDetail(); else detail.value = null;
        error.value = '';
      } catch (e) { error.value = e.message; }
    }
    async function loadDetail() {
      if (!activeId.value) { detail.value = null; return; }
      loading.value = true;
      try {
        detail.value = await api.paperDetail(activeId.value);
        lastUpdated.value = new Date().toLocaleTimeString('zh-CN', { hour12: false });
        error.value = '';
        await nextTick(); renderChart();
      } catch (e) { error.value = e.message; } finally { loading.value = false; }
    }
    function selectAccount() { detail.value = null; loadDetail(); }
    async function refreshAccount() {
      if (!activeId.value) return;
      busy.value = 'refresh'; error.value = '';
      try { await loadAccounts(); message.value = '已刷新账户数据（' + new Date().toLocaleTimeString('zh-CN', { hour12: false }) + '）'; }
      catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function silentRefresh() {
      if (busy.value || loading.value || !activeId.value) return;
      try {
        const accs = (await api.paperAccounts()).items;
        if (!accs.find(a => a.id === activeId.value)) return;
        accounts.value = accs;
        detail.value = await api.paperDetail(activeId.value);
        lastUpdated.value = new Date().toLocaleTimeString('zh-CN', { hour12: false });
        await nextTick(); renderChart();
      } catch (e) { /* 静默轮询失败不打扰用户 */ }
    }
    function onVisibilityChange() { if (document.visibilityState === 'visible') silentRefresh(); }
    async function createAccount() {
      const name = (createForm.value.name || '').trim();
      if (!name) { error.value = '请输入账户名称'; return; }
      busy.value = 'create'; error.value = ''; message.value = '';
      try {
        const d = await api.createPaper(name, Number(createForm.value.initial_cash));
        activeId.value = d.account.id;
        createForm.value.name = '';
        message.value = '已创建模拟账户「' + d.account.name + '」，初始资金 ' + Number(d.account.initial_cash).toFixed(2) + ' 元';
        await loadAccounts();
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function deleteAccount() {
      if (!activeId.value) return;
      const a = accounts.value.find(x => x.id === activeId.value);
      if (!window.confirm('删除模拟账户「' + (a ? a.name : activeId.value) + '」及其全部委托记录？')) return;
      try {
        await api.deletePaper(activeId.value);
        activeId.value = null;
        message.value = '模拟账户已删除';
        await loadAccounts(false);
      } catch (e) { error.value = e.message; }
    }
    async function placeOrder() {
      if (!activeId.value) { error.value = '请先创建/选择模拟账户'; return; }
      const f = orderForm.value;
      busy.value = 'order'; error.value = ''; message.value = '';
      try {
        const payload = { code: f.code.trim(), side: f.side, qty: Number(f.qty), note: f.note || '' };
        if (f.trade_date) payload.trade_date = f.trade_date;
        const r = await api.placeOrder(activeId.value, payload);
        message.value = r.message + (r.order && r.order.fee ? '，费用 ' + Number(r.order.fee).toFixed(2) + ' 元' : '');
        await loadAccounts();
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function applySignal() {
      if (!activeId.value) { error.value = '请先创建/选择模拟账户'; return; }
      const code = (signalCode.value || orderForm.value.code || '').trim();
      if (!code) { error.value = '请输入要跟随决策卡交易的股票代码'; return; }
      busy.value = 'signal'; error.value = ''; message.value = '';
      try {
        const r = await api.applySignal(activeId.value, { code, ratio: Number(ratio.value) });
        message.value = r.message + (r.order && r.order.fee ? '，费用 ' + Number(r.order.fee).toFixed(2) + ' 元' : '');
        if (r.order) signalCode.value = '';
        await loadAccounts();
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    function fmt(v, d = 2) { return v === null || v === undefined ? '—' : Number(v).toFixed(d); }
    function fmtPct(v) { return v === null || v === undefined ? '—' : (v > 0 ? '+' : '') + Number(v).toFixed(2) + '%'; }
    function pnlClass(v) { return v > 0 ? 'up' : (v < 0 ? 'down' : 'muted'); }

    onMounted(async () => {
      window.addEventListener('resize', resizeChart);
      window.addEventListener('focus', silentRefresh);
      document.addEventListener('visibilitychange', onVisibilityChange);
      await loadAccounts(false);
      pollTimer = setInterval(() => { if (document.visibilityState === 'visible') silentRefresh(); }, 15000);
    });
    onBeforeUnmount(() => {
      window.removeEventListener('resize', resizeChart);
      window.removeEventListener('focus', silentRefresh);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      if (chart) { chart.dispose(); chart = null; }
    });
    return { accounts, activeId, detail, loading, error, message, busy, equityEl, lastUpdated, createForm, orderForm, signalCode, ratio, selectAccount, refreshAccount, createAccount, deleteAccount, placeOrder, applySignal, fmt, fmtPct, pnlClass };
  },
  template: `
  <div class="page-head">
    <div>
      <h1>模拟交易</h1>
      <p class="sub">同花顺式模拟炒股简化版：初始资金 → 按交易日收盘价成交 → T+1 限制 → 佣金/印花税/过户费 → 每日按市值计算净值与收益。仅模拟，不接实盘。</p>
    </div>
    <div class="form-row" v-if="accounts.length">
      <select v-model="activeId" @change="selectAccount">
        <option v-for="a in accounts" :key="a.id" :value="a.id">{{ a.name }}（{{ fmt(a.total_asset) }} 元）</option>
      </select>
      <button class="btn" :disabled="!!busy" @click="refreshAccount"><span v-if="busy === 'refresh'" class="spinner"></span>{{ busy === 'refresh' ? '刷新中…' : '刷新' }}</button>
      <button class="btn btn-sm btn-danger" :disabled="!!busy" @click="deleteAccount">删除账户</button>
    </div>
  </div>

  <div v-if="error" class="banner error">{{ error }}</div>
  <div v-if="message" class="banner ok">{{ message }}</div>

  <div v-if="accounts.length === 0" class="card">
    <div class="card-title">创建你的第一个模拟账户</div>
    <div class="form-row">
      <input v-model="createForm.name" type="text" placeholder="账户名称，如 我的模拟盘" style="width: 220px" />
      <input v-model.number="createForm.initial_cash" type="number" min="1000" step="1000" placeholder="初始资金" style="width: 160px" />
      <span class="hint">元（至少 1000）</span>
      <button class="btn btn-primary" :disabled="busy === 'create'" @click="createAccount">创建账户</button>
    </div>
  </div>

  <template v-else-if="detail">
    <div class="card">
      <div class="card-title">账户概览 <span class="hint">{{ detail.account.name }} · 初始资金 {{ fmt(detail.account.initial_cash) }} 元 · 创建于 {{ detail.account.created_at }} <span v-if="lastUpdated">· 最近刷新 {{ lastUpdated }}（每 15 秒自动刷新）</span></span></div>
      <div class="metrics">
        <div class="metric"><div class="l">总资产</div><div class="v mono">{{ fmt(detail.account.total_asset) }}</div></div>
        <div class="metric"><div class="l">可用资金</div><div class="v mono">{{ fmt(detail.account.cash) }}</div></div>
        <div class="metric"><div class="l">持仓市值</div><div class="v mono">{{ fmt(detail.account.market_value) }}</div></div>
        <div class="metric"><div class="l">总收益率</div><div class="v mono" :class="pnlClass(detail.account.total_return_pct)">{{ fmtPct(detail.account.total_return_pct) }}</div></div>
        <div class="metric"><div class="l">已实现盈亏</div><div class="v mono" :class="pnlClass(detail.metrics.realized_pnl)">{{ fmt(detail.metrics.realized_pnl) }}</div></div>
        <div class="metric"><div class="l">浮动盈亏</div><div class="v mono" :class="pnlClass(detail.metrics.unrealized_pnl)">{{ fmt(detail.metrics.unrealized_pnl) }}</div></div>
        <div class="metric"><div class="l">最大回撤</div><div class="v mono down">{{ fmt(detail.metrics.max_drawdown_pct) }}%</div></div>
        <div class="metric"><div class="l">沪深300 同期</div><div class="v mono" :class="pnlClass(detail.metrics.benchmark_return_pct)">{{ detail.metrics.benchmark_return_pct === null ? '—' : fmtPct(detail.metrics.benchmark_return_pct) }}</div></div>
      </div>
    </div>

    <div class="grid-2 mt14">
      <div>
        <div class="card">
          <div class="card-title">持仓 <span class="hint">{{ detail.positions.length }} 只</span></div>
          <div class="table-wrap" v-if="detail.positions.length">
            <table>
              <thead><tr><th>股票</th><th style="text-align:right">持仓</th><th style="text-align:right">可卖</th><th style="text-align:right">成本</th><th style="text-align:right">现价</th><th style="text-align:right">市值</th><th style="text-align:right">浮动盈亏</th><th style="text-align:right">盈亏%</th></tr></thead>
              <tbody>
                <tr v-for="p in detail.positions" :key="p.code">
                  <td class="code-cell">{{ p.code }}<small>{{ p.name }}</small></td>
                  <td class="mono" style="text-align:right">{{ p.qty }}</td>
                  <td class="mono" style="text-align:right">{{ p.sellable }}</td>
                  <td class="mono" style="text-align:right">{{ fmt(p.avg_cost) }}</td>
                  <td class="mono" style="text-align:right">{{ fmt(p.price) }}<small v-if="p.price_date" class="muted" style="display:block">{{ p.price_date }}</small></td>
                  <td class="mono" style="text-align:right">{{ fmt(p.market_value) }}</td>
                  <td class="mono" style="text-align:right" :class="pnlClass(p.unrealized_pnl)">{{ fmt(p.unrealized_pnl) }}</td>
                  <td class="mono" style="text-align:right" :class="pnlClass(p.pnl_pct)">{{ fmtPct(p.pnl_pct) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="empty">暂无持仓</div>
        </div>
        <div class="card">
          <div class="card-title">净值曲线 <span class="hint">账户总资产 vs 沪深300（同起点）</span></div>
          <div ref="equityEl" class="chart-sm"></div>
          <div v-if="!detail.equity.length" class="empty">完成第一笔模拟交易后，这里会显示每日净值曲线。</div>
        </div>
      </div>

      <div>
        <div class="card">
          <div class="card-title">手动模拟下单 <span class="hint">按所选交易日收盘价成交</span></div>
          <div class="form-row" style="margin-bottom: 8px">
            <input v-model="orderForm.code" type="text" placeholder="股票代码 如 600519" style="flex:1;min-width:130px" />
            <select v-model="orderForm.side" style="width:96px"><option value="BUY">买入</option><option value="SELL">卖出</option></select>
            <input v-model.number="orderForm.qty" type="number" min="100" step="100" style="width:110px" />
            <span class="hint">股（100 的整数倍）</span>
          </div>
          <div class="form-row" style="margin-bottom: 8px">
            <input v-model="orderForm.trade_date" type="text" placeholder="交易日期 YYYY-MM-DD（留空=最新交易日）" style="flex:1;min-width:200px" />
            <input v-model="orderForm.note" type="text" placeholder="备注（可选）" style="flex:1;min-width:120px" />
          </div>
          <button class="btn btn-primary" :disabled="busy === 'order'" @click="placeOrder"><span v-if="busy === 'order'" class="spinner"></span>{{ busy === 'order' ? '提交中…' : '提交模拟委托' }}</button>
          <div class="hint" style="margin-top: 8px">规则：T+1（当日买入不可卖）、买入须 100 股整数倍、停牌/非交易日无行情拒绝成交、无杠杆。</div>
        </div>

        <div class="card">
          <div class="card-title">按最新决策卡建议模拟交易</div>
          <div class="form-row" style="margin-bottom: 8px">
            <input v-model="signalCode" type="text" placeholder="股票代码，如 600519" style="flex:1;min-width:130px" />
            <select v-model.number="ratio" style="width:130px">
              <option :value="0.1">10% 资金</option><option :value="0.2">20% 资金</option><option :value="0.5">50% 资金</option><option :value="1">全部资金</option>
            </select>
            <button class="btn btn-primary" :disabled="busy === 'signal'" @click="applySignal"><span v-if="busy === 'signal'" class="spinner"></span>跟随建议</button>
          </div>
          <div class="hint">读取该股票最新决策卡的最终建议：买入/增持 → 用可用资金的选定比例买入（向下取整到 100 股）；卖出 → 卖出全部可卖；减持 → 卖出一半可卖；持有/观望 → 不交易。若资金不足买入一手会提示；需先在「自选总览」对这只股票做过分析。</div>
        </div>
      </div>
    </div>

    <div class="card mt14">
      <div class="card-title">模拟委托记录 <span class="hint">共 {{ detail.orders.length }} 笔 · 费用含佣金（万2.5 最低5元）、过户费（0.001%）、印花税（卖出 0.05%）</span></div>
      <div class="table-wrap" v-if="detail.orders.length">
        <table>
          <thead><tr><th>时间</th><th>股票</th><th>方向</th><th style="text-align:right">数量</th><th style="text-align:right">成交价</th><th style="text-align:right">金额</th><th style="text-align:right">费用</th><th>来源</th><th>备注</th></tr></thead>
          <tbody>
            <tr v-for="o in detail.orders" :key="o.id">
              <td class="muted mono">{{ o.created_at }}</td>
              <td class="code-cell">{{ o.code }}<small>{{ o.name }}</small></td>
              <td><span class="tag" :class="o.side === 'BUY' ? 'buy' : 'sell'">{{ o.side === 'BUY' ? '买入' : '卖出' }}</span></td>
              <td class="mono" style="text-align:right">{{ o.qty }}</td>
              <td class="mono" style="text-align:right">{{ fmt(o.price) }}</td>
              <td class="mono" style="text-align:right">{{ fmt(o.amount) }}</td>
              <td class="mono" style="text-align:right">{{ fmt(o.fee) }}</td>
              <td class="muted">{{ o.source === 'signal' ? '决策卡' : '手动' }}</td>
              <td class="muted text-sm">{{ o.note || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">还没有模拟委托记录</div>
    </div>

    <div class="card mt14">
      <div class="card-title">新建另一个模拟账户</div>
      <div class="form-row">
        <input v-model="createForm.name" type="text" placeholder="账户名称" style="width: 200px" />
        <input v-model.number="createForm.initial_cash" type="number" min="1000" step="1000" placeholder="初始资金" style="width: 150px" />
        <span class="hint">元</span>
        <button class="btn" :disabled="busy === 'create'" @click="createAccount">创建账户</button>
      </div>
      <div class="hint" style="margin-top: 6px">提示：模拟交易不含分红送股与配股；若需测试历史时点，可在交易日期填入有行情的过去交易日（不能早于该账户已有委托的日期）。</div>
    </div>
  </template>

  <div v-else-if="loading" class="card empty">加载中…</div>`
};

/* ============================================================
 * 系统 / 日志
 * ============================================================ */
const System = {
  props: { meta: { type: Object, default: null } },
  emits: ['meta-updated'],
  setup(props, { emit }) {
    const llm = ref({ configured: false, api_key_masked: '', base_url: '', model: '' });
    const keyInput = ref('');
    const baseUrl = ref('');
    const model = ref('');
    const logs = ref([]);
    const loading = ref(false);
    const error = ref('');
    const message = ref('');
    const busy = ref('');
    const useLlmForJob = ref(true);

    async function loadSettings() {
      try {
        llm.value = await api.getLlmSettings();
        if (!baseUrl.value) baseUrl.value = llm.value.base_url || '';
        if (!model.value) model.value = llm.value.model || '';
        error.value = '';
      } catch (e) { error.value = e.message; }
    }
    async function loadLogs() {
      try { logs.value = (await api.logs(40)).items; } catch (e) { error.value = e.message; }
    }
    async function loadAll() {
      loading.value = true;
      await Promise.all([loadSettings(), loadLogs()]);
      loading.value = false;
    }
    async function saveLlm() {
      busy.value = 'save'; error.value = ''; message.value = '';
      try {
        const payload = { base_url: baseUrl.value.trim() || undefined, model: model.value.trim() || undefined };
        if (keyInput.value.trim()) payload.api_key = keyInput.value.trim();
        if (!payload.api_key && !llm.value.configured) { error.value = '请填写 API Key（DeepSeek 或任意 OpenAI 兼容服务）'; busy.value = ''; return; }
        llm.value = await api.saveLlmSettings(payload);
        keyInput.value = '';
        message.value = 'LLM 配置已保存到本地 data/llm.json（不入 git）。之后可在个股详情页点击「重新分析（含 LLM）」。';
        emit('meta-updated');
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    async function clearLlm() {
      if (!window.confirm('清除本地保存的 LLM API Key？')) return;
      try {
        llm.value = await api.saveLlmSettings({ clear: true });
        message.value = '已清除本地保存的 LLM API Key。';
        emit('meta-updated');
      } catch (e) { error.value = e.message; }
    }
    async function runJob() {
      busy.value = 'job'; error.value = ''; message.value = '';
      try {
        const r = await api.runJobs(useLlmForJob.value);
        if (r.ok) {
          message.value = '任务完成：' + r.counts.ok + '/' + r.counts.total + ' 只成功；LLM 已启用=' + r.llm_enabled + '，本次请求 use_llm=' + r.use_llm + '。';
        } else { error.value = r.message || '任务未全部成功，详情见日志'; }
        await loadLogs(); emit('meta-updated');
      } catch (e) { error.value = e.message; } finally { busy.value = ''; }
    }
    function shortTime(s) { return s ? String(s).slice(5) : ''; }

    onMounted(loadAll);
    return { llm, keyInput, baseUrl, model, logs, loading, error, message, busy, useLlmForJob, saveLlm, clearLlm, runJob, loadLogs, shortTime };
  },
  template: `
  <div class="page-head">
    <div>
      <h1>系统 / 日志</h1>
      <p class="sub">配置 LLM（可选）、查看数据抓取日志、手动触发每日任务、查看运行提示。</p>
    </div>
  </div>

  <div v-if="error" class="banner error">{{ error }}</div>
  <div v-if="message" class="banner ok">{{ message }}</div>

  <div class="grid-2">
    <div class="card">
      <div class="card-title">LLM 综合分析配置
        <span class="tag" :class="llm.configured ? 'blue' : 'neutral'">{{ llm.configured ? '已配置' : '未配置' }}</span>
      </div>
      <div class="hint" style="margin-bottom: 10px">支持任意 OpenAI 兼容接口，默认 DeepSeek。仅保存在本机 data/llm.json，不会提交到 git。未配置时工具仍可运行，但只给出规则结论。</div>
      <div class="kv"><span class="k">当前 Key</span><span>{{ llm.configured ? llm.api_key_masked : '（未配置）' }}</span></div>
      <div class="form-row" style="margin-top: 8px; margin-bottom: 8px">
        <input v-model="baseUrl" type="text" placeholder="Base URL，如 https://api.deepseek.com/v1" style="flex:1;min-width:220px" />
        <input v-model="model" type="text" placeholder="模型名，如 deepseek-chat" style="width:180px" />
      </div>
      <div class="form-row" style="margin-bottom: 10px">
        <input v-model="keyInput" type="password" placeholder="API Key（留空表示保持不变）" style="flex:1;min-width:240px" autocomplete="off" />
      </div>
      <div class="form-row">
        <button class="btn btn-primary" :disabled="busy === 'save'" @click="saveLlm">保存 LLM 配置</button>
        <button class="btn btn-danger" :disabled="!llm.configured" @click="clearLlm">清除 Key</button>
      </div>
      <div class="hint" style="margin-top: 10px">LLM 只根据系统提供的行情/指标/规则结果做归纳与综合建议；规则结论与 LLM 冲突时最终建议会收敛为「观望」。也可用 .env 的 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL。</div>
    </div>

    <div class="card">
      <div class="card-title">系统状态</div>
      <div v-if="meta">
        <div class="kv"><span class="k">应用版本</span><span>v{{ meta.version }} · 规则 {{ meta.rule_version }}</span></div>
        <div class="kv"><span class="k">数据最新日</span><span>{{ meta.latest_trade_date || '暂无数据' }}</span></div>
        <div class="kv"><span class="k">基准指数</span><span>{{ meta.benchmark.name }}（{{ meta.benchmark.code }}）</span></div>
        <div class="kv"><span class="k">自选数量</span><span>{{ meta.watchlist_count }} 只</span></div>
        <div class="kv"><span class="k">模拟账户</span><span>{{ meta.paper_account_count }} 个</span></div>
        <div class="kv"><span class="k">LLM 模型</span><span>{{ meta.llm.configured ? meta.llm.model : '未配置' }}</span></div>
      </div>
      <div class="card-title" style="margin-top: 14px">手动每日任务</div>
      <div class="form-row" style="margin-bottom: 8px">
        <label class="hint"><input type="checkbox" v-model="useLlmForJob" style="vertical-align:-2px" /> 同步后调用 LLM 做综合分析（未配置 Key 时自动跳过）</label>
      </div>
      <button class="btn btn-primary" :disabled="busy === 'job'" @click="runJob"><span v-if="busy === 'job'" class="spinner"></span>{{ busy === 'job' ? '任务运行中…' : '立即运行每日任务（更新行情 + 生成决策卡）' }}</button>
      <div class="hint" style="margin-top: 10px">每日任务会：同步自选股日线（akshare 主 / baostock 备）→ 同步估值与沪深300 → 重新计算规则 → 生成决策卡（如已配置 LLM 则包含 LLM 综合分析）。</div>
    </div>
  </div>

  <div class="card mt14">
    <div class="card-title">抓取 / 任务日志 <button class="btn btn-sm" @click="loadLogs">刷新</button></div>
    <div class="table-wrap" v-if="logs.length">
      <table>
        <thead><tr><th>#</th><th>任务</th><th>代码</th><th>状态</th><th style="text-align:right">行数</th><th>消息</th><th>开始</th><th>结束</th></tr></thead>
        <tbody>
          <tr v-for="l in logs" :key="l.id">
            <td class="muted mono">{{ l.id }}</td>
            <td>{{ l.job }}</td>
            <td class="mono">{{ l.code || '—' }}</td>
            <td><span class="tag" :class="l.status === 'ok' ? 'blue' : 'sell'">{{ l.status }}</span></td>
            <td class="mono" style="text-align:right">{{ l.rows }}</td>
            <td class="muted text-sm" style="max-width:420px; word-break:break-all">{{ l.message || '—' }}</td>
            <td class="muted mono text-sm">{{ shortTime(l.started_at) }}</td>
            <td class="muted mono text-sm">{{ shortTime(l.finished_at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty">暂无日志</div>
  </div>

  <div class="card mt14">
    <div class="card-title">常用命令与说明</div>
    <div class="kv"><span class="k">回填真实数据</span><span>python scripts/backfill.py --codes 600519,000001,300750 --years 2</span></div>
    <div class="kv"><span class="k">演示数据</span><span>python scripts/seed_demo.py --force（虚构行情与虚构名称，仅用于离线预览界面/模拟交易）</span></div>
    <div class="kv"><span class="k">每日任务</span><span>python scripts/daily_run.py（配置了 LLM 则含 LLM 分析；--no-llm 只用规则）</span></div>
    <div class="kv"><span class="k">轻量回测</span><span>python scripts/backtest.py --years 1（检验规则方向的边际信息，不含 LLM/估值）</span></div>
    <div class="kv"><span class="k">运行测试</span><span>.venv\Scripts\python.exe -m pytest</span></div>
    <div class="kv"><span class="k">Web 启动</span><span>.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000</span></div>
    <div class="kv"><span class="k">接口文档</span><span><a href="/docs" target="_blank">/docs</a></span></div>
  </div>`
};

/* ============================================================
 * App
 * ============================================================ */
/* ============================================================
 * AI 导师 · 对话（插件技能）
 * ============================================================ */
const TeacherChat = {
  setup() {
    const plugins = ref([]);
    const skills = ref([]);
    const watch = ref([]);
    const code = ref('');
    const skillId = ref('uzi-skill');
    const messages = ref([]);
    const input = ref('');
    const error = ref('');
    const notice = ref('');
    const loading = ref(false);
    const sending = ref(false);
    const chatScroll = ref(null);
    const savedKey = 'astock_chat_state';
    const currentSkill = computed(() => skills.value.find(s => s.id === skillId.value) || skills.value[0] || null);
    const currentStock = computed(() => watch.value.find(w => w.code === code.value) || null);
    const currentPlugin = computed(() => {
      const sk = currentSkill.value;
      return sk ? plugins.value.find(p => p.id === sk.plugin_id) : null;
    });

    function scrollBottom() {
      nextTick(() => { const el = chatScroll.value; if (el) el.scrollTop = el.scrollHeight; });
    }
    async function loadPlugins() {
      const d = await api.plugins();
      plugins.value = d.plugins || []; skills.value = d.skills || [];
      if (skills.value.length && !skills.value.find(s => s.id === skillId.value)) skillId.value = skills.value[0].id;
    }
    async function loadWatch() {
      const d = await api.watchlist();
      watch.value = d.items || [];
      if (!code.value || !watch.value.find(w => w.code === code.value)) {
        let saved = '';
        try { saved = JSON.parse(localStorage.getItem(savedKey) || '{}').code || ''; } catch (e) {}
        const real = watch.value.find(w => w.code === saved) || watch.value.find(w => !String(w.name).startsWith('演示')) || watch.value[0];
        code.value = real ? real.code : '';
      }
    }
    async function loadHistory() {
      if (!code.value || !skillId.value) { messages.value = []; return; }
      loading.value = true;
      try {
        const d = await api.chatHistory(code.value, skillId.value);
        messages.value = d.messages || []; error.value = ''; scrollBottom();
      } catch (e) { messages.value = []; error.value = e.message; }
      finally { loading.value = false; }
    }
    function saveState() { try { localStorage.setItem(savedKey, JSON.stringify({ code: code.value, skill: skillId.value })); } catch (e) {} }
    async function chooseSkill(id) { if (sending.value) return; skillId.value = id; error.value = ''; notice.value = ''; saveState(); await loadHistory(); }
    async function chooseStock() { if (sending.value) return; error.value = ''; notice.value = ''; saveState(); await loadHistory(); }
    async function refreshAll() {
      error.value = '';
      try {
        await loadPlugins(); await loadWatch();
        if (skills.value.length && !skills.value.find(s => s.id === skillId.value)) skillId.value = skills.value[0].id;
        await loadHistory();
      } catch (e) { error.value = e.message; }
    }
    async function togglePlugin(p) {
      if (sending.value) return;
      try {
        notice.value = ''; const d = await api.togglePlugin(p.id, !p.enabled);
        plugins.value = d.plugins || []; skills.value = d.skills || [];
        if (!skills.value.find(s => s.id === skillId.value)) skillId.value = skills.value.length ? skills.value[0].id : '';
        notice.value = p.name + (p.enabled ? ' 已停用' : ' 已启用'); saveState(); await loadHistory();
      } catch (e) { error.value = e.message; }
    }
    async function send(text) {
      const msg = String(text !== undefined ? text : input.value).trim();
      if (!msg || sending.value) return;
      if (!code.value) { error.value = '请先选择一只股票（自选列表为空时先去「自选总览」添加）。'; return; }
      if (!skillId.value) { error.value = '没有可用的导师技能，请启用一个插件。'; return; }
      error.value = ''; notice.value = ''; sending.value = true; input.value = '';
      messages.value.push({ role: 'user', content: msg, created_at: '' }); scrollBottom();
      try {
        const r = await api.chatAsk(code.value, { message: msg, skill: skillId.value });
        messages.value.push({ role: 'assistant', content: r.reply, created_at: '' });
      } catch (e) {
        error.value = e.message;
        try { const d = await api.chatHistory(code.value, skillId.value); messages.value = d.messages || []; } catch (e2) {}
      } finally { sending.value = false; scrollBottom(); }
    }
    async function clearChat() {
      if (sending.value || !code.value) return;
      if (!window.confirm('清空这只股票在当前导师下的对话记录？')) return;
      try { await api.chatClear(code.value, skillId.value); messages.value = []; error.value = ''; notice.value = '已清空对话记录。'; }
      catch (e) { error.value = e.message; }
    }
    function onKey(e) { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } }
    onMounted(async () => {
      try { const saved = JSON.parse(localStorage.getItem(savedKey) || '{}'); if (saved.skill) skillId.value = saved.skill; } catch (e) {}
      await refreshAll();
    });
    return { plugins, skills, watch, code, skillId, messages, input, error, notice, loading, sending, chatScroll,
             currentSkill, currentStock, currentPlugin, chooseSkill, chooseStock, togglePlugin, send, clearChat, onKey, loadHistory };
  },
  template: `
  <div class="page-head">
    <div>
      <h1>AI 导师 · 对话</h1>
      <p class="sub">选一位“导师技能”（可切换）→ 结合本地决策卡、知识库、资金流和 LightGBM 模型分，像老师一样回答“买/不买/观望”。历史对话保存在本地 SQLite。</p>
    </div>
    <div class="form-row">
      <span class="hint">当前股票</span>
      <select v-model="code" @change="chooseStock" :disabled="sending || !watch.length">
        <option v-if="!watch.length" value="">（自选为空，请先添加自选）</option>
        <option v-for="w in watch" :key="w.code" :value="w.code">{{ w.name }}（{{ w.code }}）</option>
      </select>
    </div>
  </div>

  <div v-if="error" class="banner error">{{ error }}</div>
  <div v-if="notice" class="banner ok">{{ notice }}</div>

  <div class="chat-layout">
    <aside class="chat-side">
      <div class="card side-card">
        <div class="card-title">选择导师技能 <span class="hint">{{ skills.length }} 个可用</span></div>
        <div v-if="!skills.length" class="kn-empty">没有启用的技能插件，在下方打开任意插件。</div>
        <div v-for="s in skills" :key="s.id" class="skill-card" :class="{ active: s.id === skillId, disabled: sending }" @click="chooseSkill(s.id)">
          <div class="skill-head"><span class="skill-icon">{{ s.icon || '🤖' }}</span><span class="skill-name">{{ s.name }}</span><span v-if="s.id === skillId" class="tag blue">使用中</span></div>
          <div class="skill-desc">{{ s.description }}</div>
          <div class="skill-tags"><span v-for="t in (s.tags || [])" :key="t" class="skill-tag">{{ t }}</span></div>
        </div>
        <div v-if="currentPlugin && currentPlugin.source" class="hint" style="margin-top: 8px">来源：<a :href="currentPlugin.source" target="_blank" rel="noopener">{{ currentPlugin.source }}</a> · {{ currentPlugin.license || '—' }}</div>
      </div>

      <div class="card side-card">
        <div class="card-title">技能插件 <span class="hint">一切皆插件 · 可开关</span></div>
        <div v-for="p in plugins" :key="p.id" class="plugin-row" :class="{ off: !p.enabled }">
          <div class="plugin-main">
            <div class="plugin-name"><span>{{ p.icon || '🧩' }}</span> {{ p.name }} <small class="muted">v{{ p.version }}</small></div>
            <div class="plugin-desc">{{ p.description }}</div>
            <div v-if="p.error" class="plugin-err">{{ p.error }}</div>
          </div>
          <button class="btn btn-sm" :class="p.enabled ? '' : 'btn-primary'" :disabled="sending" @click="togglePlugin(p)">{{ p.enabled ? '停用' : '启用' }}</button>
        </div>
        <div class="hint" style="margin-top: 8px">插件目录：<code>astock/plugins/&lt;插件名&gt;/</code>（plugin.json + plugin.py）；加新技能只需放一个文件夹，无需改现有代码。</div>
      </div>
    </aside>

    <section class="card chat-card">
      <div class="chat-head">
        <div>
          <div class="chat-title">{{ currentSkill ? currentSkill.icon + ' ' + currentSkill.name : 'AI 导师' }} <span class="tag blue">{{ currentStock ? currentStock.name + ' · ' + currentStock.code : '未选股票' }}</span></div>
          <div class="hint">对话内容为 AI 生成，可能出错；请结合决策卡和知识库核对，不构成投资建议。</div>
        </div>
        <div class="form-row">
          <button class="btn btn-sm" :disabled="loading" @click="loadHistory"><span v-if="loading" class="spinner"></span>刷新对话</button>
          <button class="btn btn-sm btn-danger" :disabled="sending || !messages.length" @click="clearChat">清空对话</button>
        </div>
      </div>

      <div ref="chatScroll" class="chat-scroll">
        <div v-if="!messages.length && !sending" class="chat-empty">
          <div class="chat-empty-icon">{{ currentSkill ? (currentSkill.icon || '🤖') : '🤖' }}</div>
          <div class="chat-empty-title">{{ currentSkill ? currentSkill.name : 'AI 导师' }} 准备好了</div>
          <div class="chat-empty-sub">{{ currentSkill ? currentSkill.description : '请选择一个导师技能' }}</div>
          <div class="starter-grid" v-if="currentSkill && (currentSkill.starter_questions || []).length">
            <button v-for="(q, i) in currentSkill.starter_questions" :key="i" class="starter-chip" :disabled="sending" @click="send(q)">{{ q }}</button>
          </div>
          <div class="hint" style="margin-top: 10px">可以直接打字问：比如“我 15 块买的，现在怎么办？” 导师会结合本地数据快照回答。</div>
        </div>
        <div v-for="(m, i) in messages" :key="i" class="chat-msg" :class="m.role">
          <div class="chat-avatar">{{ m.role === 'user' ? '我' : (currentSkill && currentSkill.icon ? currentSkill.icon : 'AI') }}</div>
          <div class="chat-bubble">
            <div class="chat-role">{{ m.role === 'user' ? '我' : (currentSkill ? currentSkill.name : 'AI 导师') }}</div>
            <div class="chat-text">{{ m.content }}</div>
          </div>
        </div>
        <div v-if="sending" class="chat-msg assistant">
          <div class="chat-avatar">{{ currentSkill && currentSkill.icon ? currentSkill.icon : 'AI' }}</div>
          <div class="chat-bubble"><div class="chat-role">{{ currentSkill ? currentSkill.name : 'AI 导师' }}</div><div class="chat-text typing"><span class="dot"></span>正在翻本地数据、组织语言…（约 10~30 秒）</div></div>
        </div>
        <div v-if="loading && !messages.length" class="hint" style="text-align:center; padding: 10px">加载历史对话…</div>
      </div>

      <div class="chat-input-row">
        <textarea v-model="input" rows="2" :disabled="sending" placeholder="问老师：现在能买吗？/ 帮我用几位大佬的视角看看 / 我持仓了该怎么办？（Enter 发送，Shift+Enter 换行）" @keydown="onKey"></textarea>
        <button class="btn btn-primary" :disabled="sending || !input.trim()" @click="send()"><span v-if="sending" class="spinner"></span>{{ sending ? '思考中…' : '发送' }}</button>
      </div>
      <div class="chat-disclaimer">AI 导师会读取：最新决策卡（规则 + LLM）、本地知识库（财务/资金流/公告/新闻）、LightGBM 模型分与最近 12 条对话。历史记录只存在本地 <code>data/astock.db</code>，不会进入 Git。</div>
    </section>
  </div>`
};

/* ============================================================
 * v1.2.0：字体缩放 / Three.js 背景 / 滚动渐入
 * ============================================================ */
const FONT_KEY = 'astock_font_scale';
const FONT_STEPS = [0.92, 1.0, 1.12, 1.25, 1.4];

function applyFontScaleValue(scale) {
  const s = Number(scale) || 1;
  document.documentElement.style.setProperty('--font-scale', String(s));
  document.documentElement.setAttribute('data-font', s >= 1.3 ? 'xl' : (s >= 1.12 ? 'lg' : 'md'));
}
function currentFontScale() {
  try { return parseFloat(localStorage.getItem(FONT_KEY)) || 1; } catch (e) { return 1; }
}

function initBackground3D() {
  if (!window.THREE || !window.WebGLRenderingContext) return;
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const canvas = document.getElementById('bg3d');
  if (!canvas) return;
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: 'low-power' });
  } catch (e) { return; }
  try {
    renderer.setClearColor(0x000000, 0);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(60, window.innerWidth / Math.max(window.innerHeight, 1), 0.1, 600);
    camera.position.set(0, 0, 62);

    // 粒子场
    const COUNT = 420;
    const pos = new Float32Array(COUNT * 3);
    const col = new Float32Array(COUNT * 3);
    const palette = [new THREE.Color(0x4f8cff), new THREE.Color(0x8b5cf6), new THREE.Color(0x22d3ee), new THREE.Color(0x9bbcff)];
    for (let i = 0; i < COUNT; i++) {
      pos[i * 3] = (Math.random() - 0.5) * 190;
      pos[i * 3 + 1] = (Math.random() - 0.5) * 110;
      pos[i * 3 + 2] = -120 + Math.random() * 150;
      const c = palette[i % palette.length];
      const dim = 0.55 + Math.random() * 0.45;
      col[i * 3] = c.r * dim; col[i * 3 + 1] = c.g * dim; col[i * 3 + 2] = c.b * dim;
    }
    const pgeo = new THREE.BufferGeometry();
    pgeo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    pgeo.setAttribute('color', new THREE.BufferAttribute(col, 3));
    const pmat = new THREE.PointsMaterial({ size: 0.62, vertexColors: true, transparent: true, opacity: 0.78, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true });
    const points = new THREE.Points(pgeo, pmat);
    scene.add(points);

    // 漂浮线框几何体
    const shapes = [];
    const defs = [
      { geo: new THREE.IcosahedronGeometry(7.5, 0), color: 0x4f8cff, x: -42, y: 22, z: -28, op: 0.22 },
      { geo: new THREE.OctahedronGeometry(5.5, 0), color: 0x8b5cf6, x: 48, y: -16, z: -38, op: 0.26 },
      { geo: new THREE.TorusGeometry(6, 1.8, 8, 26), color: 0x22d3ee, x: 36, y: 26, z: -52, op: 0.18 },
      { geo: new THREE.TetrahedronGeometry(5.8, 0), color: 0x6a8dff, x: -34, y: -26, z: -22, op: 0.20 }
    ];
    defs.forEach((d, i) => {
      const m = new THREE.MeshBasicMaterial({ color: d.color, wireframe: true, transparent: true, opacity: d.op });
      const mesh = new THREE.Mesh(d.geo, m);
      mesh.position.set(d.x, d.y, d.z);
      mesh.userData = { baseX: d.x, baseY: d.y, phase: i * 1.37 };
      scene.add(mesh); shapes.push(mesh);
    });

    const mouse = { x: 0, y: 0 };
    window.addEventListener('pointermove', (e) => {
      mouse.x = (e.clientX / Math.max(window.innerWidth, 1) - 0.5) * 2;
      mouse.y = (e.clientY / Math.max(window.innerHeight, 1) - 0.5) * 2;
    }, { passive: true });

    function resizeBg() {
      const w = window.innerWidth, h = Math.max(window.innerHeight, 1);
      renderer.setSize(w, h, false);
      camera.aspect = w / h; camera.updateProjectionMatrix();
    }
    window.addEventListener('resize', resizeBg);
    resizeBg();

    let raf = null, running = true, last = performance.now();
    function tick(now) {
      if (!running) return;
      raf = requestAnimationFrame(tick);
      const dt = Math.min((now - last) / 1000, 0.05); last = now;
      const t = now * 0.001;
      points.rotation.y += dt * 0.012;
      points.rotation.x = Math.sin(t * 0.06) * 0.05;
      shapes.forEach((s, i) => {
        s.rotation.x += dt * (0.05 + 0.018 * i);
        s.rotation.y += dt * (0.07 + 0.014 * i);
        s.position.y = s.userData.baseY + Math.sin(t * (0.32 + i * 0.07) + s.userData.phase) * 3.2;
        s.position.x = s.userData.baseX + Math.sin(t * 0.19 + i) * 2.2;
      });
      camera.position.x += (mouse.x * 7 - camera.position.x) * Math.min(1, dt * 1.4);
      camera.position.y += (-mouse.y * 4 - camera.position.y) * Math.min(1, dt * 1.4);
      camera.lookAt(0, 0, 0);
      renderer.render(scene, camera);
    }
    raf = requestAnimationFrame(tick);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { running = false; cancelAnimationFrame(raf); }
      else if (!running) { running = true; last = performance.now(); raf = requestAnimationFrame(tick); }
    });
  } catch (e) {
    try { renderer.dispose(); } catch (e2) {}
  }
}

let revealObserver = null;
function setupReveal() {
  if (!('IntersectionObserver' in window)) return;
  const els = document.querySelectorAll('.card:not(.reveal-bound)');
  if (!els.length) return;
  if (!revealObserver) {
    revealObserver = new IntersectionObserver((entries) => {
      entries.forEach((en) => {
        if (en.isIntersecting) { en.target.classList.add('in'); revealObserver.unobserve(en.target); }
      });
    }, { threshold: 0.04, rootMargin: '0px 0px -3% 0px' });
  }
  els.forEach((el) => { el.classList.add('reveal-bound'); revealObserver.observe(el); });
}

const App = {
  components: { Watchlist, StockDetail, Paper, System, TeacherChat },
  setup() {
    const view = ref('watchlist');
    const meta = ref(null);
    const selected = ref('');
    const metaError = ref('');
    const fontIdx = ref(1);
    const fontPct = computed(() => Math.round(FONT_STEPS[fontIdx.value] * 100));
    let revealTimer = null;
    let domObserver = null;

    function setFontIndex(i) {
      fontIdx.value = Math.max(0, Math.min(FONT_STEPS.length - 1, i));
      applyFontScaleValue(FONT_STEPS[fontIdx.value]);
      try { localStorage.setItem(FONT_KEY, String(FONT_STEPS[fontIdx.value])); } catch (e) {}
    }
    function incFont() { if (fontIdx.value < FONT_STEPS.length - 1) setFontIndex(fontIdx.value + 1); }
    function decFont() { if (fontIdx.value > 0) setFontIndex(fontIdx.value - 1); }
    function resetFont() { setFontIndex(1); }
    function loadSavedFont() {
      let saved = null;
      try { saved = parseFloat(localStorage.getItem(FONT_KEY)); } catch (e) {}
      if (saved) {
        const found = FONT_STEPS.findIndex((s) => Math.abs(s - saved) < 0.01);
        if (found >= 0) fontIdx.value = found;
      }
      applyFontScaleValue(FONT_STEPS[fontIdx.value]);
    }

    async function loadMeta() {
      try { meta.value = await api.meta(); metaError.value = ''; } catch (e) { metaError.value = e.message; }
    }
    function go(v) { view.value = v; if (v !== 'detail') selected.value = ''; window.scrollTo({ top: 0 }); }
    function openStock(code) { selected.value = code; view.value = 'detail'; window.scrollTo({ top: 0 }); }
    onMounted(() => {
      loadMeta();
      loadSavedFont();
      initBackground3D();
      setupReveal();
      if ('MutationObserver' in window) {
        domObserver = new MutationObserver(() => { clearTimeout(revealTimer); revealTimer = setTimeout(setupReveal, 160); });
        const root = document.getElementById('app');
        if (root) domObserver.observe(root, { childList: true, subtree: true });
      }
    });
    onBeforeUnmount(() => { if (domObserver) domObserver.disconnect(); clearTimeout(revealTimer); });
    return { view, meta, selected, metaError, loadMeta, go, openStock, fontIdx, FONT_STEPS, fontPct, incFont, decFont, resetFont };
  },
  template: `
  <header class="topbar">
    <div class="brand"><span class="logo">A</span>自选股决策小工具</div>
    <nav class="nav">
      <button :class="{ active: view === 'watchlist' }" @click="go('watchlist')">自选总览</button>
      <button :class="{ active: view === 'paper' }" @click="go('paper')">模拟交易</button>
      <button :class="{ active: view === 'teacher' }" @click="go('teacher')">AI 导师</button>
      <button :class="{ active: view === 'system' }" @click="go('system')">系统 / 日志</button>
    </nav>
    <div class="font-ctl" title="调节界面字号（自动记住；字体放大后布局自动换行/堆叠）">
      <button @click="decFont" :disabled="fontIdx === 0" aria-label="减小字号">A−</button>
      <span class="font-pct" @click="resetFont" title="点击恢复标准字号">{{ fontPct }}%</span>
      <button @click="incFont" :disabled="fontIdx === FONT_STEPS.length - 1" aria-label="增大字号">A+</button>
    </div>
    <div class="top-meta">
      <span v-if="meta" class="tag muted">数据日期 {{ meta.latest_trade_date || '暂无' }}</span>
      <span v-if="meta && meta.llm_configured" class="tag blue">LLM 已配置 · {{ meta.llm.model }}</span>
      <span v-else-if="meta" class="tag neutral">LLM 未配置（仅规则结论）</span>
      <span v-if="metaError" class="tag sell">后端未连接</span>
    </div>
  </header>

  <main class="container">
    <Watchlist v-if="view === 'watchlist'" @open="openStock" @updated="loadMeta" />
    <StockDetail v-else-if="view === 'detail' && selected" :code="selected" @back="go('watchlist')" @updated="loadMeta" />
    <Paper v-else-if="view === 'paper'" />
    <TeacherChat v-else-if="view === 'teacher'" />
    <System v-else :meta="meta" @meta-updated="loadMeta" />

    <div class="footer-note">
      免责声明：本工具仅用于个人学习与研究，所有结论（包括规则打分与 LLM 分析）均为基于历史数据的概率性判断，不构成投资建议，不承诺任何收益。股市有风险，决策请独立判断。
      <span v-if="meta"> · 版本 v{{ meta.version }} · 规则 {{ meta.rule_version }}</span>
    </div>
  </main>`
};

createApp(App).mount('#app');
