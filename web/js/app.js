/**
 * FinAgent v4.0 Web UI — Five-Dimension Analysis Dashboard
 *
 * State machine: idle → fetching → analyzing → complete
 * Account mode submits once and subscribes to durable task events.
 */
const App = (() => {
  /* ── State ─────────────────────────────────────────────────────── */
  let phase = 'idle';
  let running = false;
  let timerInterval = null;
  let startTime = null;
  let tokenCount = 0;
  let currentStock = '';
  let currentJobId = null;
  let companyName = '';
  let activeEventSource = null;
  let chartInstances = [];  // track Chart.js instances for cleanup

  /* ── DOM Refs ──────────────────────────────────────────────────── */
  const $ = (sel) => document.querySelector(sel);
  const dom = {
    app: $('#app'),
    stockCode: $('#stockCode'),
    fiscalYear: $('#fiscalYear'),
    btnAnalyze: $('#btnAnalyze'),
    btnStop: $('#btnStop'),
    emptyState: $('#emptyState'),
    dimensionDashboard: $('#dimensionDashboard'),
    dimensionStatus: $('#dimensionStatus'),
    reportPanel: $('#reportPanel'),
    kpiRow: $('#kpiRow'),
    chartsRow: $('#chartsRow'),
    verdictCard: $('#verdictCard'),
    verdictBadge: $('#verdictBadge'),
    verdictBody: $('#verdictBody'),
    finTable: $('#finTable'),
    risksCard: $('#risksCard'),
    risksList: $('#risksList'),
    factcheckCard: $('#factcheckCard'),
    factcheckSummary: $('#factcheckSummary'),
    factcheckList: $('#factcheckList'),
    tokenCounter: $('#tokenCounter'),
    elapsedTime: $('#elapsedTime'),
    connectionDot: $('#connectionDot'),
    connectionLabel: $('#connectionLabel'),
    stockBadgeCode: $('#stockBadgeCode'),
  };

  /* ── Stage map (backend stage → UI pipeline dot) ───────────────── */
  const STAGE_MAP = {
    'fetch': 'fetch', 'data_quality': 'quality',
    'dimensions': 'dimensions',
    'growth': 'dimensions', 'profitability': 'dimensions',
    'financial_health': 'dimensions', 'operational_efficiency': 'dimensions',
    'valuation': 'dimensions', 'fact_check': 'factcheck',
    'synthesis': 'complete', 'output': 'complete',
  };

  const DIM_LABELS = {
    growth: '成长性', profitability: '盈利能力',
    financial_health: '财务健康', operational_efficiency: '运营效率',
    valuation: '估值分析',
  };

  /* ── XSS 防护：所有来自 LLM/服务端的内容必须经 esc() 转义后插入 ── */
  function esc(s) {
    if (s === null || s === undefined) return '';
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /* ── Init ───────────────────────────────────────────────────────── */
  let signedIn = false;
  let canEdit = false;
  let ready = false;
  let storageKey;
  let pendingTask;
  const taskRoot = '/api/v1/tasks';

  function remember(task) {
    pendingTask = task;
    try {
      if (task) sessionStorage.setItem(storageKey, JSON.stringify(task));
      else sessionStorage.removeItem(storageKey);
    } catch (_) { /* In-memory recovery remains available. */ }
  }

  async function checkSession() {
    if (!signedIn) return;
    const resp = await fetch('/api/auth/me', {cache: 'no-store'}).catch(() => null);
    if (!resp) return;
    if (resp.status === 401) location.replace('/login');
    else if (resp.ok && (await resp.json()).username !== document.getElementById('currentUser').textContent) {
      location.reload();
    }
  }

  async function init() {
    try {
      const mode = await fetch('/api/auth/mode', {cache: 'no-store'});
      if (!mode.ok) throw new Error('mode');
      signedIn = (await mode.json()).accounts;
      const resp = await fetch('/api/auth/me', {cache: 'no-store'});
      if (resp.status === 401 && signedIn) return location.replace('/login');
      if (resp.ok) {
        const user = await resp.json();
        canEdit = user.role === 'admin';
        document.getElementById('benchmarkActions').hidden = !canEdit;
        if (signedIn) {
          document.getElementById('currentUser').textContent = user.username;
          const logout = document.getElementById('logoutButton');
          logout.hidden = false;
          logout.onclick = async () => {
            const result = await fetch('/api/auth/logout', {method: 'POST'});
            if (result.ok) location.replace('/login');
            else dom.connectionLabel.textContent = '退出失败，请重试';
          };
        }
        window.addEventListener('focus', checkSession);
        loadBenchmarks();
        dom.connectionDot.classList.add('online');
        dom.connectionLabel.textContent = '已连接';
        ready = true;
        dom.btnAnalyze.disabled = false;
        if (signedIn) {
          $('#questionBox').hidden = false;
          storageKey = 'finagent.task.' + user.username;
          try { pendingTask = JSON.parse(sessionStorage.getItem(storageKey)); } catch (_) {}
          if (pendingTask) {
            dom.stockCode.value = pendingTask.stock;
            dom.fiscalYear.value = pendingTask.year;
            $('#question').value = pendingTask.question || '';
            if (pendingTask.id) startAnalysisSSE();
            else dom.connectionLabel.textContent = '提交未确认，点击开始重试';
          }
        }
        return;
      }
    } catch (e) { /* no backend */ }
    dom.connectionDot.classList.add('offline');
    dom.connectionLabel.textContent = '后端未连接';
  }

  /* ── Timer ──────────────────────────────────────────────────────── */
  function startTimer() {
    startTime = Date.now();
    timerInterval = setInterval(() => {
      const elapsed = Math.floor((Date.now() - startTime) / 1000);
      const mins = Math.floor(elapsed / 60);
      const secs = elapsed % 60;
      dom.elapsedTime.textContent = `${mins}:${String(secs).padStart(2, '0')}`;
    }, 500);
  }

  function stopTimer() {
    if (timerInterval) { clearInterval(timerInterval); timerInterval = null; }
  }

  /* ── Phase transitions ──────────────────────────────────────────── */
  function setPhase(p) {
    phase = p;
    dom.app.setAttribute('data-phase', p);
  }

  function showDimensionDashboard() {
    dom.emptyState.style.display = 'none';
    dom.reportPanel.style.display = 'none';
    dom.dimensionDashboard.style.display = 'flex';
  }

  function showReport() {
    dom.dimensionDashboard.style.display = 'none';
    dom.reportPanel.style.display = 'block';
  }

  /* ── Pipeline stage dots ────────────────────────────────────────── */
  function setStageActive(stage) {
    const mapped = STAGE_MAP[stage] || stage;
    document.querySelectorAll('.pipeline-stage').forEach(el => {
      const dot = el.querySelector('.stage-dot');
      if (el.dataset.stage === mapped) {
        dot.classList.add('active');
        dot.classList.remove('done');
      }
    });
  }

  function setStageDone(stage) {
    const mapped = STAGE_MAP[stage] || stage;
    document.querySelectorAll('.pipeline-stage').forEach(el => {
      const dot = el.querySelector('.stage-dot');
      if (el.dataset.stage === mapped) {
        dot.classList.remove('active');
        dot.classList.add('done');
      }
    });
  }

  /* ── Dimension cards ────────────────────────────────────────────── */
  function setDimensionActive(dimName) {
    const card = document.getElementById(`dimCard-${dimName}`);
    if (card) card.classList.add('active');
    const dot = document.getElementById(`dimDot-${dimName}`);
    if (dot) { dot.classList.add('active'); dot.classList.remove('done'); }
    dom.dimensionStatus.textContent = `分析中: ${DIM_LABELS[dimName] || dimName}`;
  }

  function setDimensionDone(dimName) {
    const card = document.getElementById(`dimCard-${dimName}`);
    if (card) card.classList.remove('active');
    const dot = document.getElementById(`dimDot-${dimName}`);
    if (dot) { dot.classList.remove('active'); dot.classList.add('done'); }
  }

  function fillDimensionCard(dimName, data) {
    const body = document.getElementById(`dimBody-${dimName}`);
    if (!body) return;
    const sentimentLabels = { positive: '向好', negative: '承压', neutral: '中性' };
    const sentiment = sentimentLabels[data.sentiment] || data.sentiment || '中性';
    const cls = data.sentiment === 'positive' ? 'positive' : data.sentiment === 'negative' ? 'negative' : 'neutral';
    const findings = (data.key_findings || []).map(f => `<li>${esc(f)}</li>`).join('');
    body.innerHTML = `
      <div class="dim-sentiment-tag ${cls}">${esc(sentiment)}</div>
      <div class="dim-confidence">置信度 ${Math.round((Number(data.confidence) || 0) * 100)}%</div>
      <ul class="dim-findings">${findings}</ul>
    `;
  }

  /* ── SSE handler ────────────────────────────────────────────────── */
  function startAnalysisSSE() {
    if (!ready || running) return;
    const stock = dom.stockCode.value.trim() || '600519';

    // Validate stock code before connecting
    if (!/^\d{6}$/.test(stock)) {
      dom.emptyState.style.display = 'flex';
      dom.emptyState.querySelector('.empty-title').textContent = `股票代码格式错误: '${stock}'`;
      dom.emptyState.querySelector('.empty-desc').innerHTML = '应为 6 位数字，如 600519';
      return;
    }
    if (!'036'.includes(stock[0])) {
      dom.emptyState.style.display = 'flex';
      dom.emptyState.querySelector('.empty-title').textContent = `股票代码 '${stock}' 不符合规则`;
      dom.emptyState.querySelector('.empty-desc').innerHTML = 'A 股代码需以 0/3/6 开头';
      return;
    }

    const year = dom.fiscalYear.value.trim();
    if (signedIn && year && !/^[0-9]{4}$/.test(year)) {
      dom.connectionLabel.textContent = '请输入四位财年';
      return;
    }
    document.querySelectorAll('.stage-dot').forEach(dot => dot.classList.remove('active', 'done'));
    running = true;
    dom.btnAnalyze.disabled = true;
    dom.btnStop.disabled = false;
    tokenCount = 0;
    dom.tokenCounter.textContent = '0 tokens';
    // Restore empty state text (may have been overwritten by error)
    dom.emptyState.querySelector('.empty-title').textContent = '输入股票代码，启动五维度智能分析';
    dom.emptyState.querySelector('.empty-desc').innerHTML = 'AI 将从成长性、盈利能力、财务健康、运营效率、估值五个维度<br>深度分析财报数据，并自动核验数字准确性。';
    // Clear any previous state
    dom.dimensionStatus.textContent = '正在连接...';
    document.querySelectorAll('.dim-card-body').forEach(el => el.innerHTML = '');
    document.querySelectorAll('.dim-status-dot').forEach(el => el.className = 'dim-status-dot');
    document.querySelectorAll('.dim-card').forEach(el => el.classList.remove('active'));
    setPhase('analyzing');
    showDimensionDashboard();
    dom.reportPanel.style.display = 'none';
    if (dom.factcheckCard) dom.factcheckCard.style.display = 'none';
    startTimer();

    currentStock = stock;
    currentJobId = null;
    dom.stockBadgeCode.textContent = stock;
    dom.connectionDot.classList.add('active');
    dom.connectionLabel.textContent = '分析中';

    if (signedIn) {
      dom.btnStop.disabled = true;
      submitOrResume(stock, year);
      return;
    }
    const url = `/api/analyze?stock=${stock}${year ? '&year=' + year : ''}`;
    const es = new EventSource(url);
    activeEventSource = es;

    es.addEventListener('job_id', (e) => {
      try {
        const data = JSON.parse(e.data);
        currentJobId = data.job_id || null;
      } catch (_) { /* ignore */ }
    });

    bindStages(es);
    bindLocalEvents(es);
  }

  function bindStages(es) {
    es.addEventListener('stage_start', (e) => {
      const data = JSON.parse(e.data);
      const stage = data.stage;
      setStageActive(stage);
      // Update status text for every stage
      const labels = {
        fetch: '正在获取数据...', data_quality: '正在核验数据质量...',
        dimensions: '正在并行分析五个维度...',
        growth: '分析中: 成长性', profitability: '分析中: 盈利能力',
        financial_health: '分析中: 财务健康', operational_efficiency: '分析中: 运营效率',
        valuation: '分析中: 估值', fact_check: '正在核验数字准确性...',
        synthesis: '正在生成综合结论...', output: '正在生成报告...',
      };
      dom.dimensionStatus.textContent = labels[stage] || stage;
      if (stage === 'growth' || stage === 'profitability' || stage === 'financial_health'
          || stage === 'operational_efficiency' || stage === 'valuation') {
        setDimensionActive(stage);
      }
    });

    es.addEventListener('stage_end', (e) => {
      const data = JSON.parse(e.data);
      const stage = data.stage;
      setStageDone(stage);
      if (stage === 'growth' || stage === 'profitability' || stage === 'financial_health'
          || stage === 'operational_efficiency' || stage === 'valuation') {
        setDimensionDone(stage);
      }
    });

  }

  function bindLocalEvents(es) {
    es.addEventListener('token', () => {
      // Don't show chunk count — it's not meaningful to users.
      // Real token count will be displayed when the report arrives.
    });

    es.addEventListener('llm_text', (e) => {
      const data = JSON.parse(e.data);
      const msg = data.message || '';
      // Try to parse as dimension analysis JSON
      try {
        const parsed = JSON.parse(msg);
        if (parsed.dimension && parsed.key_findings) {
          fillDimensionCard(parsed.dimension, parsed);
        }
      } catch (_) { /* not JSON, skip */ }
    });

    es.addEventListener('info', (e) => {
      const data = JSON.parse(e.data);
      dom.dimensionStatus.textContent = data.message || '';
    });

    es.addEventListener('analysis_error', (e) => {
      try {
        const data = JSON.parse(e.data);
        const msg = data.message || '未知错误';
        dom.dimensionStatus.innerHTML = `<span style="color:var(--color-vermillion)">${esc(msg)}</span>`;
      } catch (_) { /* ignore */ }
      // Stop retrying — close connection and reset UI
      es.close();
      activeEventSource = null;
      stopTimer();
      dom.emptyState.style.display = 'flex';
      dom.dimensionDashboard.style.display = 'none';
      dom.connectionLabel.textContent = '错误';
      dom.connectionDot.classList.remove('active');
      dom.btnAnalyze.disabled = false;
      dom.btnStop.disabled = true;
      running = false;
    });

    es.addEventListener('report_data', (e) => {
      const data = JSON.parse(e.data);
      es.close();
      activeEventSource = null;
      setPhase('complete');
      stopTimer();
      // Show real token count from metadata
      const realTokens = data.metadata?.total_tokens || 0;
      dom.tokenCounter.textContent = realTokens > 0 ? `${realTokens.toLocaleString()} tokens` : `${tokenCount} chunks`;
      buildReportFromWM(data);
      showReport();
      dom.connectionDot.classList.remove('active');
      dom.connectionDot.classList.add('online');
      dom.connectionLabel.textContent = '完成';
      dom.btnAnalyze.disabled = false;
      dom.btnStop.disabled = true;
      running = false;
    });

    es.onerror = () => {
      checkSession();
      // Only handle connection errors if the analysis is still running
      // (SSE 'error' events already handled above and set running=false)
      if (running && phase !== 'complete') {
        es.close();
        activeEventSource = null;
        dom.emptyState.style.display = 'flex';
        dom.dimensionDashboard.style.display = 'none';
        dom.dimensionStatus.textContent = '连接中断，请重试';
        dom.connectionLabel.textContent = '连接中断';
        running = false;
        dom.btnAnalyze.disabled = false;
        dom.btnStop.disabled = true;
        stopTimer();
      }
    };
  }

  function finishTask(label, wm, markdown) {
    activeEventSource?.close();
    activeEventSource = null;
    stopTimer();
    if (wm) {
      const meta = wm.metadata || {};
      const tokens = (meta.total_tokens || 0).toLocaleString();
      dom.tokenCounter.textContent = meta.missing_usage ? `已知 ${tokens} tokens · ${meta.missing_usage} 次用量未知` : `${tokens} tokens`;
      const brief = ['facts', 'decline'].includes(meta.research?.mode);
      for (const child of dom.reportPanel.children) {
        if (!['briefText', 'exportBar'].includes(child.id)) child.hidden = brief;
      }
      $('#briefText').style.display = brief ? 'block' : 'none';
      $('#briefText').textContent = brief ? markdown : '';
      if (!brief) buildReportFromWM(wm);
      setPhase('complete');
      showReport();
    } else {
      setPhase('idle');
      dom.emptyState.style.display = 'flex';
      dom.dimensionDashboard.style.display = 'none';
      dom.emptyState.querySelector('.empty-title').textContent = label;
      dom.emptyState.querySelector('.empty-desc').textContent = '可重新开始分析';
    }
    dom.connectionDot.classList.remove('active');
    dom.connectionLabel.textContent = label;
    running = false;
    dom.btnAnalyze.disabled = false;
    dom.btnStop.disabled = true;
  }

  async function submitOrResume(stock, year) {
    const question = $('#question').value.trim();
    if (!pendingTask || pendingTask.stock !== stock || pendingTask.year !== year ||
        (pendingTask.question || '') !== question) {
      remember({key: crypto.randomUUID(), stock, year, question});
    }
    if (!pendingTask.id) {
      dom.dimensionStatus.textContent = '正在提交任务…';
      try {
        const response = await fetch(taskRoot, {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'Idempotency-Key': pendingTask.key},
          body: JSON.stringify({stock_code: stock, year: year || null, question: question || undefined}),
        });
        if (response.status === 401) return location.replace('/login');
        if (response.status === 429) {
          remember(null);
          return finishTask('待处理任务已达上限，请稍后重试');
        }
        if (!response.ok) {
          if (response.status < 500) remember(null);
          throw new Error('submission');
        }
        remember({...pendingTask, id: (await response.json()).task_id});
      } catch (_) {
        finishTask('提交未确认，请用相同参数重试');
        return;
      }
    }
    currentJobId = pendingTask.id;
    dom.btnStop.disabled = false;
    watchTask(currentJobId, 0);
  }

  function queueLabel(reason) {
    return {
      cooldown: '已排队，等待模型服务恢复',
      rpm: '已排队，等待模型请求额度',
      concurrency: '已排队，等待分析槽位',
      scheduled: '已排队，等待调度时间',
      deadline: '排队时限已到，正在确认状态',
    }[reason] || '已排队，等待 Worker';
  }

  function watchTask(id, cursor) {
    const es = new EventSource(`${taskRoot}/${id}/events?after=${cursor}`);
    activeEventSource = es;
    es.onopen = () => { dom.connectionLabel.textContent = '已连接'; };
    const advance = e => {
      const seq = Number(e.lastEventId);
      if (activeEventSource !== es || seq <= cursor) e.stopImmediatePropagation();
      else cursor = seq;
    };
    for (const kind of ['stage_start', 'stage_end', 'status']) es.addEventListener(kind, advance);
    bindStages(es);
    es.addEventListener('status', e => {
      const {status} = JSON.parse(e.data);
      const label = {queued: '已排队，等待 Worker', running: '正在分析', cancelling: '正在取消'}[status];
      if (label) {
        dom.connectionLabel.textContent = dom.dimensionStatus.textContent = label;
        dom.btnStop.disabled = status === 'cancelling';
      } else recover(false);
    });
    es.addEventListener('waiting', e => {
      if (activeEventSource !== es) return;
      const {reason, deadline} = JSON.parse(e.data);
      dom.dimensionStatus.textContent = queueLabel(reason);
      dom.connectionLabel.textContent = '最晚领取 ' + new Date(deadline).toLocaleTimeString();
    });
    es.addEventListener('session_expired', () => {
      es.close();
      location.replace('/login');
    });
    function recover(reset) {
      if (activeEventSource !== es) return;
      es.close();
      activeEventSource = null;
      reconcile(id, reset ? null : cursor);
    }
    es.addEventListener('reset', () => recover(true));
    es.onerror = () => recover(false);
  }

  // After an interruption, only GET state/events. Never repeat a submit on reconnect.
  async function reconcile(id, cursor) {
    if (!running || id !== currentJobId) return;
    const retry = () => {
      dom.connectionLabel.textContent = '连接中断，正在恢复…';
      setTimeout(() => reconcile(id, cursor), 2000);
    };
    try {
      const response = await fetch(`${taskRoot}/${id}`);
      if (response.status === 401) return location.replace('/login');
      if (response.status === 404) {
        remember(null);
        return finishTask('任务不可用');
      }
      if (!response.ok) return retry();
      const state = await response.json();
      if (['queued', 'running', 'cancelling'].includes(state.status)) {
        dom.btnStop.disabled = state.status === 'cancelling';
        dom.dimensionStatus.textContent = {queued: queueLabel(state.wait_reason), running: '正在分析', cancelling: '正在取消'}[state.status];
        const after = cursor === null || cursor > state.last_seq ? state.last_seq : cursor;
        setTimeout(() => watchTask(id, after), 1000);
        return;
      }
      if (!state.run_id) {
        remember(null);
        if (state.timeout_reason === 'queue_timeout') return finishTask('排队超时，请重新提交');
        return finishTask({failed: '分析失败', timed_out: '分析超时', cancelled: '已取消'}[state.status] || '报告已删除');
      }
      const result = await fetch('/api/history/' + state.run_id);
      if (result.status === 401) return location.replace('/login');
      if (result.status === 404) {
        remember(null);
        return finishTask('报告已删除');
      }
      if (!result.ok) return retry();
      const run = await result.json();
      remember(null);
      const label = {partial: '部分完成，请核对', insufficient: '数据不足', completed: '完成'}[state.status];
      try { finishTask(label, run.json_data, run.report_md); }
      catch (_) { finishTask('报告展示失败，请检查历史记录'); }
    } catch (_) { retry(); }
  }

  async function stopAnalysis() {
    if (signedIn) {
      if (!running || !currentJobId) return;
      const id = currentJobId;
      dom.btnStop.disabled = true;
      try {
        const result = await fetch(`${taskRoot}/${id}/cancel`, {method: 'POST'});
        if (result.status === 401) return location.replace('/login');
        if (!result.ok) throw new Error('cancel');
      } catch (_) {
        if (running && currentJobId === id) {
          dom.connectionLabel.textContent = '取消未确认，请重试';
          dom.btnStop.disabled = false;
        }
      }
      return;
    }
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    // Tell server to reset the running flag
    const stopUrl = `/api/stop${currentJobId ? '?job_id=' + encodeURIComponent(currentJobId) : ''}`;
    fetch(stopUrl, {method: 'POST'}).catch(() => {});
    running = false;
    stopTimer();
    setPhase('idle');
    dom.emptyState.querySelector('.empty-title').textContent = '输入股票代码，启动五维度智能分析';
    dom.emptyState.querySelector('.empty-desc').innerHTML = 'AI 将从成长性、盈利能力、财务健康、运营效率、估值五个维度<br>深度分析财报数据，并自动核验数字准确性。';
    dom.emptyState.style.display = 'flex';
    dom.dimensionDashboard.style.display = 'none';
    dom.reportPanel.style.display = 'none';
    dom.btnAnalyze.disabled = false;
    dom.btnStop.disabled = true;
    dom.connectionDot.classList.remove('active');
    dom.connectionLabel.textContent = '已终止';
  }

  /* ── Report builder ─────────────────────────────────────────────── */
  function buildReportFromWM(wm) {
    const ed = wm.extracted_data || {};
    const core = ed.core || {};
    const meta = wm.report_meta || {};

    companyName = ed.company_name || meta.company_name || '';
    dom.stockBadgeCode.textContent = `${companyName} (${ed.stock_code || ''})`;

    // KPI cards
    buildKPIRow(core);

    // Charts
    buildCharts(wm);

    // Verdict from synthesis
    buildSynthesisVerdict(wm);

    // Financial table
    buildFinTable(wm);

    // Risk flags
    buildRisks(wm);

    // Fact check
    buildFactCheckPanel(wm.fact_check, wm.metadata?.narrative_audit);

  }

  function buildKPIRow(core) {
    const kpis = [
      { label: '营业总收入', value: core.revenue, unit: '亿', fmt: v => v != null ? `${(v).toFixed(1)}亿` : 'N/A' },
      { label: '归母净利润', value: core.net_profit, unit: '亿', fmt: v => v != null ? `${(v).toFixed(1)}亿` : 'N/A' },
      { label: 'ROE', value: core.roe, unit: '%', fmt: v => v != null ? `${(v * 100).toFixed(1)}%` : 'N/A' },
      { label: 'PE', value: core.pe_ratio, unit: '', fmt: v => v != null ? Number(v).toFixed(1) : 'N/A' },
    ];
    dom.kpiRow.innerHTML = kpis.map(k => `
      <div class="kpi-card">
        <div class="kpi-label">${k.label}</div>
        <div class="kpi-value">${k.fmt(k.value)}</div>
      </div>
    `).join('');
  }

  function buildCharts(wm) {
    // Destroy old chart instances before creating new ones
    chartInstances.forEach(c => c.destroy());
    chartInstances = [];

    const historyRev = wm.extracted_data?.history_revenue || [];
    const historyNp = wm.extracted_data?.history_net_profit || [];

    // Revenue bar chart
    if (historyRev.length >= 2) {
      const canvas = document.getElementById('canvasRevenue');
      if (canvas && window.Chart) {
        const c = new Chart(canvas, {
          type: 'bar',
          data: {
            labels: historyRev.map(d => d.year),
            datasets: [{
              label: '营收 (亿元)', data: historyRev.map(d => d.value),
              backgroundColor: '#1F4E79',
            }],
          },
          options: { responsive: true, plugins: { legend: { display: false } } },
        });
        chartInstances.push(c);
      }
    }

    // Growth rate line chart
    if (historyRev.length >= 2 && historyNp.length >= 2) {
      const canvas = document.getElementById('canvasProfit');
      if (canvas && window.Chart) {
        const revYoY = historyRev.slice(1).map((d, i) => {
          const prev = historyRev[i].value;
          return prev ? ((d.value - prev) / prev * 100) : null;
        });
        const npYoY = historyNp.slice(1).map((d, i) => {
          const prev = historyNp[i].value;
          return prev ? ((d.value - prev) / prev * 100) : null;
        });
        const c2 = new Chart(canvas, {
          type: 'line',
          data: {
            labels: historyRev.slice(1).map(d => d.year),
            datasets: [
              { label: '营收增速 %', data: revYoY, borderColor: '#1F4E79' },
              { label: '净利增速 %', data: npYoY, borderColor: '#C0392B' },
            ],
          },
          options: { responsive: true },
        });
        chartInstances.push(c2);
      }
    }
  }

  function buildSynthesisVerdict(wm) {
    const dims = wm.dimension_results || {};
    const synthesis = dims._synthesis || {};

    const overall = synthesis.overall_sentiment || 'N/A';
    const cls = overall === 'positive' ? 'bullish' : overall === 'concern' ? 'bearish' : 'neutral';

    dom.verdictBadge.textContent = overall;
    dom.verdictBadge.className = `verdict-badge ${cls}`;

    const entries = ['growth', 'profitability', 'financial_health', 'operational_efficiency', 'valuation']
      .map(name => {
        const da = dims[name];
        if (!da) return `<div class="verdict-col"><div class="verdict-col-title">${esc(DIM_LABELS[name])}</div><div>数据不足</div></div>`;
        const findings = (da.key_findings || []).map(f => `<div class="verdict-argument verified"><span>•</span><span>${esc(f)}</span></div>`).join('');
        return `<div class="verdict-col"><div class="verdict-col-title">${esc(DIM_LABELS[name])}</div>${findings}</div>`;
      }).join('');

    dom.verdictBody.innerHTML = `
      <div class="verdict-summary" style="flex-direction:column">
        ${synthesis.one_line_summary ? `<p>${esc(synthesis.one_line_summary)}</p>` : ''}
        ${entries}
        ${synthesis.core_insight ? `<p style="margin-top:var(--space-3);font-style:italic">${esc(synthesis.core_insight)}</p>` : ''}
      </div>
    `;
  }

  function buildFinTable(wm) {
    const ed = wm.extracted_data || {};
    const core = ed.core || {};
    const targetYear = parseInt(ed.fiscal_year) || 2024;
    const prevYear = String(targetYear - 1);

    const findPrev = (arr, yr) => {
      if (!arr) return null;
      const found = arr.find(d => d.year === yr);
      return found ? found.value : null;
    };

    const prevRev = findPrev(ed.history_revenue, prevYear);
    const prevNp = findPrev(ed.history_net_profit, prevYear);

    const fmtY = v => v != null ? `${v.toFixed(1)}亿` : 'N/A';
    const fmtP = v => v != null ? `${(v * 100).toFixed(1)}%` : 'N/A';
    const yoy = (cur, prev) => {
      if (cur == null || prev == null || prev === 0) return '—';
      return `${((cur - prev) / Math.abs(prev) * 100).toFixed(1)}%`;
    };

    const rows = [
      ['营业总收入', fmtY(core.revenue), fmtY(prevRev), yoy(core.revenue, prevRev)],
      ['归母净利润', fmtY(core.net_profit), fmtY(prevNp), yoy(core.net_profit, prevNp)],
      ['毛利率', fmtP(core.gross_margin), fmtP(findPrev(ed.history_gross_margin, prevYear)), '—'],
      ['ROE', fmtP(core.roe), fmtP(findPrev(ed.history_roe, prevYear)), '—'],
      ['资产负债率', fmtP(core.debt_ratio), fmtP(findPrev(ed.history_debt_ratio, prevYear)), '—'],
    ];

    dom.finTable.innerHTML = `
      <table class="fin-table">
        <thead><tr>${['指标', '当期', '上期', '变化'].map(h => `<th>${h}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody>
      </table>
    `;
  }

  function buildRisks(wm) {
    const synthesis = (wm.dimension_results || {})._synthesis || {};
    const risks = synthesis.ranked_risks || [];
    if (risks.length === 0) {
      dom.risksCard.style.display = 'none';
      return;
    }
    dom.risksCard.style.display = 'block';
    dom.risksList.innerHTML = risks.map(r =>
      `<div class="risk-item"><span class="risk-severity ${esc(r.severity || 'low')}">${esc(r.severity || '?')}</span> ${esc(r.risk)}</div>`
    ).join('');
  }

  function buildFactCheckPanel(fc, audit) {
    if (!fc?.total_claims && !audit?.checked) {
      if (dom.factcheckCard) dom.factcheckCard.style.display = 'none';
      return;
    }
    if (!dom.factcheckCard) return;
    dom.factcheckCard.style.display = 'block';
    const structured = fc?.total_claims
      ? `结构化指标通过 ${fc.verified_count}/${fc.total_claims} 项，偏差 ${fc.mismatch_count} 项，无法核验 ${fc.unverifiable_count} 项。`
      : '';
    const prose = audit?.checked
      ? `正文规则检查 ${audit.checked} 项，数值一致 ${audit.consistent} 项，隐藏 ${audit.withheld} 处。定性判断未核验。` : '';
    dom.factcheckSummary.textContent = structured + prose;
    dom.factcheckList.innerHTML = (fc?.claims || []).map(c => {
      const icon = c.status === 'verified' ? '✓' : '✗';
      const cls = c.status === 'verified' ? 'fc-verified' : 'fc-mismatch';
      const actual = c.actual_value != null ? c.actual_value : 'N/A';
      return `<div class="fc-claim ${cls}"><span>${icon}</span> ${esc(c.field_path)}: ${esc(c.claimed_value)} vs ${esc(actual)}</div>`;
    }).join('');
  }

  /* ── 行业基准管理 ──────────────────────────────────────────────── */
  const BM_METRICS = [
    { key: 'roe', label: 'ROE', pct: true },
    { key: 'gross_margin', label: '毛利率', pct: true },
    { key: 'net_margin', label: '净利率', pct: true },
    { key: 'debt_ratio', label: '资产负债率', pct: true },
    { key: 'revenue_yoy', label: '营收增速', pct: true },
  ];

  async function loadBenchmarks() {
    const empty = document.getElementById('benchmarksEmpty');
    const select = document.getElementById('benchmarkIndustry');
    const metricsDiv = document.getElementById('benchmarkMetrics');
    const actions = document.getElementById('benchmarkActions');
    const msg = document.getElementById('benchmarkMsg');
    if (!select) return;
    try {
      const resp = await fetch('/api/benchmarks');
      if (!resp.ok) { if (msg) msg.textContent = '加载失败'; return; }
      const data = await resp.json();
      const industries = Object.keys(data.industries || {}).filter(k => !k.startsWith('_'));
      if (industries.length === 0) {
        if (empty) empty.style.display = '';
        select.style.display = 'none';
        metricsDiv.style.display = 'none';
        actions.style.display = 'none';
        return;
      }
      if (empty) empty.style.display = 'none';
      select.style.display = '';
      select.innerHTML = industries
        .map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
      select.onchange = () => renderBenchmarkMetrics(data.industries);
      renderBenchmarkMetrics(data.industries);
    } catch (_) {
      if (msg) msg.textContent = '无法连接后端';
    }
  }

  function renderBenchmarkMetrics(industries) {
    const select = document.getElementById('benchmarkIndustry');
    const metricsDiv = document.getElementById('benchmarkMetrics');
    const actions = document.getElementById('benchmarkActions');
    const msg = document.getElementById('benchmarkMsg');
    const name = select.value;
    const entry = industries[name] || {};
    if (msg) msg.textContent = '';
    metricsDiv.style.display = '';
    actions.style.display = canEdit ? '' : 'none';
    metricsDiv.innerHTML = BM_METRICS.map(m => {
      const v = entry[m.key];
      const shown = v != null ? (m.pct ? (v * 100).toFixed(1) : v) : '';
      return `<div class="benchmark-row">
        <span class="benchmark-label">${esc(m.label)}</span>
        <input class="input benchmark-input" data-key="${m.key}" ${canEdit ? '' : 'readonly'} value="${esc(shown)}"
               placeholder="N/A"${m.pct ? ' data-pct="1"' : ''}>
      </div>`;
    }).join('');
  }

  async function saveBenchmark() {
    const select = document.getElementById('benchmarkIndustry');
    const msg = document.getElementById('benchmarkMsg');
    const metrics = {};
    document.querySelectorAll('.benchmark-input').forEach(input => {
      const raw = input.value.trim();
      if (raw === '') return;
      const num = parseFloat(raw);
      if (isNaN(num)) return;
      metrics[input.dataset.key] = input.dataset.pct ? num / 100 : num;
    });
    if (Object.keys(metrics).length === 0) {
      if (msg) msg.textContent = '没有可保存的指标';
      return;
    }
    try {
      const resp = await fetch(`/api/benchmarks/${encodeURIComponent(select.value)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ metrics }),
      });
      const data = await resp.json();
      if (msg) msg.textContent = resp.ok ? '已保存 ✓' : (data.error || '保存失败');
      if (resp.ok) loadBenchmarks();
    } catch (_) {
      if (msg) msg.textContent = '保存失败：无法连接后端';
    }
  }

  async function deleteBenchmark() {
    const select = document.getElementById('benchmarkIndustry');
    const msg = document.getElementById('benchmarkMsg');
    if (!confirm(`确定删除行业基准「${select.value}」？`)) return;
    try {
      const resp = await fetch(`/api/benchmarks/${encodeURIComponent(select.value)}`, {
        method: 'DELETE',
      });
      const data = await resp.json();
      if (msg) msg.textContent = resp.ok ? '已删除' : (data.error || '删除失败');
      if (resp.ok) loadBenchmarks();
    } catch (_) {
      if (msg) msg.textContent = '删除失败：无法连接后端';
    }
  }

  /* ── Export ──────────────────────────────────────────────────────── */  function downloadMarkdown() {
    const a = document.createElement('a');
    a.href = signedIn ? `${taskRoot}/${currentJobId}/export/markdown` : '/api/export/markdown' + (currentJobId ? '?job_id=' + encodeURIComponent(currentJobId) : '');
    a.download = '';
    a.click();
  }

  function downloadExcel() {
    const a = document.createElement('a');
    a.href = signedIn ? `${taskRoot}/${currentJobId}/export/excel` : '/api/export/excel' + (currentJobId ? '?job_id=' + encodeURIComponent(currentJobId) : '');
    a.download = '';
    a.click();
  }

  function downloadJSON() {
    const a = document.createElement('a');
    a.href = signedIn ? `${taskRoot}/${currentJobId}/export/json` : '/api/export/json' + (currentJobId ? '?job_id=' + encodeURIComponent(currentJobId) : '');
    a.download = '';
    a.click();
  }

  /* ── Public API ─────────────────────────────────────────────────── */
  return {
    init,
    startAnalysis: startAnalysisSSE,
    stopAnalysis,
    downloadMarkdown,
    downloadExcel,
    downloadJSON,
    loadBenchmarks,
    saveBenchmark,
    deleteBenchmark,
  };
})();

// Auto-init
document.addEventListener('DOMContentLoaded', () => App.init());
window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
