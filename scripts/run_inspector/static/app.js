'use strict';
const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const icons = {
  db: 'M4 6v12c0 5 16 5 16 0V6M4 6c0-5 16-5 16 0s-16 5-16 0m0 6c0 5 16 5 16 0',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
  refresh: 'M20 11a8 8 0 1 0-2 7M20 4v7h-7',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
  x: 'M5 5l14 14M5 19 19 5',
  copy: 'M9 9h11v12H9zM15 6V3H4v12h2',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 6v6l4 2',
  model: 'M5 5h14v14H5zM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3M9 9h6v6H9z',
  tool: 'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
  child: 'M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM12 8v4m-6 4v-4h12v4',
  tokens: 'M12 2l9 5-9 5-9-5zm-9 10 9 5 9-5M3 17l9 5 9-5',
  list: 'M3 6h2m4 0h12M3 12h2m4 0h12M3 18h2m4 0h12',
  download: 'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
};
const icon = (name) =>
  '<i><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  icons[name] +
  '"/></svg></i>';
document.querySelectorAll('[data-icon]').forEach((el) => (el.outerHTML = icon(el.dataset.icon)));
const statusNames = {
  completed: '已完成',
  failed: '失败',
  running: '运行中',
  pending: '排队中',
  started: '已开始',
  cancelled: '已取消',
  cancelling: '取消中',
  timeout: '超时',
  interrupted: '中断',
  blocked: '拦截',
  error: '异常',
  success: '成功',
};
function tag(s) {
  const cls = ['completed', 'success'].includes(s)
    ? 'good'
    : ['failed', 'error', 'timeout', 'blocked', 'interrupted', '异常'].includes(s)
      ? 'bad'
      : ['running', 'started', '示例数据'].includes(s)
        ? 'live'
        : ['pending', 'cancelling', '慢调用', '重试', '排队'].includes(s)
          ? 'warn'
          : '';
  return s
    ? '<span class="tag ' + cls + '">' + esc(Object.hasOwn(statusNames, s) ? statusNames[s] : s) + '</span>'
    : '—';
}
const num = (n) => (n == null ? '—' : Number(n).toLocaleString('zh-CN'));
const sec = (n) => (n == null ? '—' : num(n) + ' s');
const short = (s) => (s.length > 18 ? s.slice(0, 9) + '…' + s.slice(-5) : s);
const when = (s) => (s ? s.replace('T', ' ').slice(0, 19) : '—');
const pretty = (value) =>
  '<pre>' + esc(typeof value === 'string' ? value : JSON.stringify(value, null, 2)) + '</pre>';
const empty = (msg) => '<div class="empty">' + esc(msg) + '</div>';
const modes = {
  timeline: '执行时间线',
  children: '子任务',
  repeat: '重复命令',
  performance: '性能分析',
  errors: '异常与重试',
  events: '流事件',
};
const palette = {
  模型: '#756adb',
  工具: '#188f7c',
  委派: '#4989d8',
  排队: '#e6a238',
  异常: '#dc534d',
  步骤: '#9aa9be',
};
let data,
  demo = false,
  tab = 'timeline',
  refs = [],
  recent = [],
  offset = 0,
  more = false;
let auto = false,
  timer,
  revision = 0,
  busy = false,
  focus = 'all',
  actor = '',
  term = '',
  base = 0;
let events = [],
  eventMore = false,
  eventBusy = false,
  eventError = '',
  activeRun = '',
  lastList = 0;
const byGroup = (g) => data.summary.filter((r) => r.分组.startsWith(g));
const calls = () =>
  data.timeline.filter(
    (r) =>
      !data.legacy &&
      ['异常', '重试', '慢调用', '调用'].includes(r.重点) &&
      !['API'].includes(r.执行方) &&
      !r.关联ID?.startsWith('SSE#'),
  );
const isRetry = (r) => r.重点 === '重试' || r.说明?.split(' · ').includes('重试');
const queue = () => data.timeline.filter((r) => r.重点 === '排队');
const children = () => data.timeline.filter((r) => r.重点 === '子任务');
const errors = () =>
  data.legacy && !byGroup('02').length
    ? data.timeline
        .filter((r) => r.重点 === '异常')
        .map((r) => ({
          项目: r.动作,
          状态: r.状态,
          执行方或任务ID: r.执行方,
          北京时间: r.开始或事件时间,
          秒: r.耗时秒,
          详情: { 错误: r.说明 },
        }))
    : byGroup('02');
function repeatCount() {
  const seen = new Set(),
    repeated = new Set();
  for (const row of data.repeat) {
    if (row.命令组 == null) continue;
    if (seen.has(row.命令组)) repeated.add(row.命令组);
    seen.add(row.命令组);
  }
  return repeated.size;
}
const idOf = (row) => (row.关联ID || '').split(' ').slice(1).join(' ');
const mono = (value) => '<span class="mono">' + esc(value ?? '—') + '</span>';
function notice(msg = '') {
  $('notice').textContent = msg;
  $('notice').hidden = !msg;
}
async function api(path, body) {
  const res = await fetch('/api/' + path, {
    method: body ? 'POST' : 'GET',
    headers: { 'Content-Type': 'application/json', 'X-Inspector': '1' },
    body: body ? JSON.stringify({ ...body, env: $('env').value }) : undefined,
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || '查询失败，请检查诊断服务。');
  return res.json();
}
const sessionTitle = (run) => run.session_title?.trim() || '新的 Agent 对话';
const userInput = (run) =>
  (run.user_input?.trim() || '暂无文本输入') + (run.input_truncated ? '…（已截断）' : '');
function paintList() {
  $('runs').innerHTML =
    recent
      .map(
        (r, i) =>
          '<button class="run ' +
          (activeRun === r.run_id ? 'active' : '') +
          '" data-run="' +
          i +
          '" title="' +
          esc(r.run_id) +
          '"><div class="space"><strong class="ellipsis" title="' +
          esc(sessionTitle(r)) +
          '">' +
          esc(sessionTitle(r)) +
          '</strong>' +
          tag(r.status) +
          '</div><div class="prompt-preview" title="' +
          esc(userInput(r)) +
          '">' +
          esc(userInput(r)) +
          '</div><div class="space">' +
          mono(short(r.run_id)) +
          '<span>' +
          sec(r.seconds) +
          '</span></div><div class="space"><span class="user ellipsis">' +
          esc(r.user_id) +
          '</span><span>' +
          esc(when(r.created_at)) +
          '</span></div></button>',
      )
      .join('') || empty('没有匹配的运行记录');
  $('pager').innerHTML =
    offset || more
      ? '<div class="space"><button id="prev" ' +
        (!offset ? 'disabled' : '') +
        '>上一页</button><small>第 ' +
        (offset / 30 + 1) +
        ' 页</small><button id="next" ' +
        (!more ? 'disabled' : '') +
        '>下一页</button></div>'
      : '';
}
function resetView() {
  clearTimeout(timer);
  revision++;
  busy = false;
  auto = false;
  zoom = 1;
  repeatsOnly = false;
  tab = 'timeline';
  activeRun = '';
  data = null;
  $('metrics').innerHTML = $('tabs').innerHTML = $('mainHead').innerHTML = '';
  $('view').innerHTML = '';
  notice();
  $('details').close();
  $('content').replaceChildren();
  refs = [];
  events = [];
}
let sample,
  currentFilter = '';
function chooseEnvironment() {
  const env = $('env').value;
  demo = env === 'demo';
  try {
    sessionStorage.setItem('inspector.env', env);
  } catch {}
  lastList++;
  resetView();
  sample = null;
  currentFilter = '';
  statsTicket++;
  $('statsResult').replaceChildren();
  $('statsForm').reset();
  customDates = false;
  $('userId').value = $('search').value = $('status').value = '';
  $('env').classList.toggle('production', env === 'prod');
  return $('statistics').hidden ? list() : loadStats();
}
function showVersionMismatch() {
  $('source').textContent = '版本不匹配';
  $('env').disabled = $('reload').disabled = $('statsPage').disabled = true;
  notice('页面与诊断服务的接口版本不匹配，请重启诊断服务后刷新页面。');
}
async function initialize() {
  if (location.protocol === 'file:') {
    notice('直接打开 HTML 文件无法连接数据库。请先启动诊断服务。');
    $('view').innerHTML = '<a href="http://127.0.0.1:8096/">打开本机诊断台</a>';
    $('env').disabled = $('reload').disabled = true;
    return;
  }
  try {
    const config = await api('config');
    if (!Array.isArray(config?.available)) return showVersionMismatch();
    const { available } = config;
    for (const opt of $('env').options) {
      if (opt.value !== 'demo' && !available.includes(opt.value)) {
        opt.disabled = true;
        opt.textContent += ' · 未配置';
      }
    }
    let previous;
    try {
      previous = sessionStorage.getItem('inspector.env');
    } catch {}
    if (previous && [...$('env').options].some((opt) => opt.value === previous)) $('env').value = previous;
    else $('env').value = 'default';
    await chooseEnvironment();
  } catch (e) {
    notice(e.message);
  }
}
function showDemo() {
  resetView();
  activeRun = sample.run.run_id;
  data = sample;
  events = sample.events.rows;
  eventMore = eventBusy = false;
  eventError = '';
  base = 0;
  term = actor = '';
  focus = 'all';
  paintList();
  paint();
}
async function list(page = 0) {
  if ($('env').disabled) return;
  const ticket = ++lastList;
  const user_id = $('userId').value.trim(),
    search = $('search').value.trim(),
    status = $('status').value;
  const filter = JSON.stringify([user_id, search, status]);
  if (currentFilter !== filter) {
    page = 0;
    currentFilter = filter;
    resetView();
    recent = [];
    offset = 0;
    more = false;
    paintList();
    $('runs').innerHTML = empty('正在查询…');
  }
  $('source').textContent = '正在查询…';
  try {
    let result;
    if (demo) {
      const fixture = sample || (await (await fetch('/static/sample.json')).json());
      if (ticket !== lastList) return;
      sample = fixture;
      const r = sample.run;
      const matches =
        (!user_id || r.user_id === user_id) &&
        (!status || status === r.status) &&
        [r.run_id, r.thread_id].some((v) => v.toLowerCase().includes(search.toLowerCase()));
      result = { runs: matches ? [r] : [], more: false };
    } else {
      result = await api('runs', { user_id, search, status, offset: page });
    }
    if (ticket !== lastList) return;
    // Older servers serve the new static files but omit both prompts and lookup warnings.
    if (!result.warnings?.length && result.runs.some((r) => !Object.hasOwn(r, 'user_input'))) {
      resetView();
      $('runs').innerHTML = empty('请重启诊断服务后刷新页面');
      $('pager').replaceChildren();
      return showVersionMismatch();
    }
    if ($('statistics').hidden) $('source').textContent = demo ? '离线示例' : '已连接 · 只读';
    recent = result.runs;
    offset = page;
    more = result.more;
    paintList();
    notice((result.warnings || []).join(' '));
    if (!recent.length) {
      resetView();
      $('view').innerHTML = empty('没有匹配的运行记录，请调整筛选条件。');
    } else if (!recent.some((r) => r.run_id === activeRun)) {
      loadRun(recent[0].run_id);
    }
  } catch (e) {
    if (ticket !== lastList) return;
    resetView();
    recent = [];
    more = false;
    offset = 0;
    paintList();
    if ($('statistics').hidden) $('source').textContent = '连接失败';
    notice(e.message);
    $('view').innerHTML = '<button id="retryList">重新连接</button>';
  }
}
$('env').onchange = chooseEnvironment;
function schedule() {
  clearTimeout(timer);
  if (auto && !busy && !demo && $('statistics').hidden)
    timer = setTimeout(() => ($('details').open ? schedule() : loadRun(activeRun, true)), 10000);
}
async function loadRun(id, refresh = false) {
  if (demo) return showDemo();
  if (refresh && busy) return;
  clearTimeout(timer);
  if (!refresh) {
    resetView();
    activeRun = id;
    term = actor = '';
    focus = 'all';
    base = 0;
    paintList();
    $('view').innerHTML = empty('正在查询运行记录…');
  }
  const ticket = ++revision;
  busy = true;
  if ($('refresh')) $('refresh').disabled = true;
  try {
    const result = await api('inspect', { run_id: id });
    if (ticket !== revision) return;
    data = result;
    events = [];
    eventMore = true;
    eventBusy = false;
    eventError = '';
    recent = recent.map((r) => {
      if (r.run_id !== id) return r;
      const input = Array.from(data.run.user_input || '');
      return {
        ...data.run,
        user_input: input.slice(0, 300).join(''),
        input_truncated: data.run.input_truncated || input.length > 300,
      };
    });
    if (data.run.completed_at) auto = false;
    paintList();
    paint();
    if (tab === 'events') await loadEvents();
  } catch (e) {
    if (ticket !== revision) return;
    auto = false;
    if ($('auto')) $('auto').checked = false;
    notice(e.message + (refresh ? ' 当前仍显示上一次查询结果。' : ''));
    if (!refresh) $('view').innerHTML = '<button id="retry">重新查询</button>';
  } finally {
    if (ticket === revision) {
      busy = false;
      if ($('refresh')) $('refresh').disabled = false;
      schedule();
    }
  }
}
let childByID = new Map();
function paint() {
  childByID = new Map(byGroup('03 子任务').map((r) => [r.执行方或任务ID, r]));
  const r = data.run,
    d = byGroup('01')[0]?.详情 || {};
  const list = calls(),
    models = list.filter((x) => x.动作 === '模型');
  const warnings = Object.entries(data.warnings).map(([k, v]) => k + ' · ' + v);
  if (data.truncated.length)
    warnings.push(data.truncated.join('、') + ' 仅显示前 5,000 行，以下统计可能不完整。');
  notice(
    data.legacy ? '当前库不支持完整时间线，已改用日志记录时间。' + warnings.join(' ') : warnings.join(' '),
  );
  $('mainHead').innerHTML =
    '<div class="title"><div class="run-heading"><div class="row"><h1>' +
    esc(sessionTitle(r)) +
    '</h1>' +
    tag(r.status) +
    '<button id="copy" class="run-id" title="复制运行 ID">' +
    esc(r.run_id) +
    icon('copy') +
    '</button></div><div class="meta"><span>用户 ' +
    esc(r.user_id) +
    '</span><span>会话 ' +
    esc(r.thread_id) +
    '</span><span>' +
    esc(when(r.created_at)) +
    ' 开始 · 北京时间</span></div></div><div class="tools">' +
    (!demo && !r.completed_at
      ? '<label class="check muted"><input id="auto" type="checkbox" ' +
        (auto ? 'checked' : '') +
        '>10 秒刷新</label>'
      : '') +
    (!demo ? '<button id="refresh">' + icon('refresh') + '刷新</button>' : '') +
    '<button id="export" title="导出当前诊断快照，不含连接信息和原始流事件">' +
    icon('download') +
    '导出 JSON</button></div></div>' +
    '<div class="run-prompt"><strong>本轮输入</strong><span>' +
    esc(userInput(r)) +
    '</span></div>';
  const hasTimeline = !data.warnings['run_timeline.sql'];
  const items = [
    [
      'clock',
      '运行耗时',
      sec(r.seconds),
      r.completed_at ? '结束于 ' + when(r.completed_at).slice(11) : '截至本次查询',
    ],
    [
      'model',
      '模型调用',
      num(hasTimeline ? models.length : null),
      hasTimeline ? '重试 ' + models.filter((x) => isRetry(x)).length + ' 次' : '缺少调用记录',
    ],
    [
      'tool',
      '工具调用',
      num(hasTimeline ? list.length - models.length : null),
      '主任务计时 ' + num(data.warnings['run_tool_loops.sql'] ? null : data.tools.length) + ' 次',
    ],
    [
      'child',
      '子任务',
      num(d.子任务数 ?? (hasTimeline ? children().length : null)),
      hasTimeline ? '最长排队 ' + sec(queue().reduce((m, x) => Math.max(m, duration(x)), 0)) : '缺少排队记录',
    ],
    [
      'tokens',
      'Tokens',
      num(d.预算计数tokens ?? r.usage?.total_tokens),
      d.预算计数tokens != null ? '主、子任务合计' : '主任务用量',
    ],
  ];
  $('metrics').innerHTML = items
    .map(
      ([ic, name, value, sub]) =>
        '<div class="metric"><div class="row">' +
        icon(ic) +
        name +
        '</div><strong>' +
        esc(value) +
        '</strong><small>' +
        esc(sub) +
        '</small></div>',
    )
    .join('');
  render();
}
function panel(title, html, extra = '', note = '') {
  return (
    '<article class="panel"><div class="space panel-head"><h2>' +
    title +
    '</h2>' +
    extra +
    '</div>' +
    html +
    (note ? '<div class="note">' + esc(note) + '</div>' : '') +
    '</article>'
  );
}
function link(row, label) {
  const index = refs.push(row) - 1;
  return ' data-info="' + index + '" tabindex="0" title="' + esc(label || '查看详情') + '"';
}
function table(headers, rows, blank = '暂无符合条件的记录') {
  if (!rows.length) return empty(blank);
  return (
    '<div class="table-box"><table><thead><tr>' +
    headers.map((h) => '<th>' + esc(h) + '</th>').join('') +
    '</tr></thead><tbody>' +
    rows
      .map(
        ([row, ...cells]) =>
          '<tr' + link(row) + '>' + cells.map((v) => '<td>' + (v ?? '—') + '</td>').join('') + '</tr>',
      )
      .join('') +
    '</tbody></table></div>'
  );
}
function parsed(value) {
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}
const fold = (label, body) => '<details><summary>' + esc(label) + '</summary>' + body + '</details>';
const hint = (text) => '<div class="hint">' + esc(text) + '</div>';
function section(title, value) {
  return '<h3>' + esc(title) + '</h3>' + pretty(value === '' ? '（空字符串）' : value);
}
function details(row) {
  const ref = String(row.关联ID || '');
  const eventId =
    row.详情?.event_id ||
    (row.执行方 !== 'API' && !['子任务', '排队'].includes(row.重点) ? ref.match(/^(\d+)(?: |$)/)?.[1] : null);
  const event = row.payload ? parsed(row.payload) : null;
  const cid =
    row.调用ID ||
    row.详情?.工具调用 ||
    event?.tool_call_id ||
    (row.执行方 === '主' && row.动作 !== '模型' ? idOf(row) : '');
  const title = row.动作 || row.项目 || row.工具 || event?.tool_type || row.event || '调用详情';
  $('detailTitle').textContent = title;
  const meta = [
    row.执行方 || row.执行方或任务ID,
    row.开始或事件时间 || row.开始,
    row.耗时秒 != null ? sec(row.耗时秒) : '',
  ].filter(Boolean);
  let html = '<div class="meta">' + tag(row.状态 || row.回调状态) + esc(meta.join('　·　')) + '</div>';
  if (row.说明) html += '<p class="detail-note">' + esc(row.说明) + '</p>';
  if (eventId || cid) html += '<div id="related"><p class="muted">正在加载调用详情…</p></div>';
  if (row.重点 === '子任务' || row.重点 === '排队') {
    const child = byGroup('03 子任务').find((c) => c.执行方或任务ID === row.关联ID);
    if (child) html += section('子任务记录', child);
  }
  if (!data.legacy && eventId && !row.详情) {
    const err = byGroup('02').find((x) => String(x.详情?.event_id) === String(eventId));
    if (err) html += section('异常与后续尝试', err.详情);
  }
  if (row.payload) html += section('事件内容' + (row.truncated ? ' · 已截断' : ''), event);
  const { payload, ...rest } = row;
  $('content').innerHTML =
    html + (eventId || cid || row.payload ? fold('原始记录字段', pretty(rest)) : section('记录字段', rest));
  $('details').showModal();
  $('details').scrollTop = 0;
  if (eventId || cid) loadDetail($('related'), row, eventId, cid);
}

function toolHtml(res, cid, selected) {
  const starts = res.events.filter((r) => r.event === 'tool.call.started').length;
  const reused = starts > 1 || res.events.length - starts > 1 || res.timings.length > 1;
  let html = '<div class="call-id">' + mono(cid) + '</div>';
  if (reused) html += hint('同一 ID 有多条记录。以下按事件顺序展示，无法唯一配对。');
  if (!res.events.length) html += hint('没有找到对应的请求和回调。');
  if (res.events.length && !starts) html += hint('未找到工具请求，无法显示原始输入。');
  if (starts && res.events.length === starts) html += hint('尚未找到返回结果或失败回调。');
  for (const r of res.events) {
    const p = parsed(r.payload);
    const start = r.event === 'tool.call.started',
      failed = r.event === 'tool.call.failed';
    const target =
      selected != null && String(selected) === String(r.sequence) && res.source !== 'agent_messages';
    html +=
      '<div class="trace-event' +
      (target ? ' selected' : '') +
      '"><div class="meta">' +
      tag(start ? '请求' : failed ? 'failed' : 'completed') +
      esc(
        [
          p?.tool_type || p?.tool_name,
          (res.source === 'agent_messages' ? '消息 #' : '事件 #') + r.sequence,
          when(r.created_at),
          target ? '当前记录' : '',
        ]
          .filter(Boolean)
          .join(' · '),
      ) +
      '</div>';
    if (r.truncated || !p || typeof p !== 'object') {
      html += section(r.truncated ? '原始内容 · 已截断至 32,000 字符' : '原始内容', r.payload);
    } else if (start) {
      if (p.arguments?.command != null) {
        const { command, ...args } = p.arguments;
        html += section('执行命令', command);
        if (Object.keys(args).length) html += section('其他输入参数', args);
      } else html += section('输入参数', p.arguments ?? '未记录');
    } else {
      let result = failed ? (p.error ?? p.result) : p.result;
      if (res.source === 'agent_messages' && ['text', 'json'].includes(result?.type)) result = result.content;
      if (failed && result?.message) html += section('错误信息', result.message);
      else html += section(failed ? '错误信息' : '输出结果', result === undefined ? '未记录' : result);
    }
    html += '</div>';
  }
  if (res.more) html += hint('同 ID 事件和计时各显示前 50 条。');
  if (res.warnings?.length) html += hint(res.warnings.join(' '));
  return html + fold('原始事件与计时 · ' + (res.source || '示例'), pretty(res));
}
async function loadTool(dest, cid, selected) {
  try {
    const result = demo
      ? {
          events: events.filter((r) => parsed(r.payload)?.tool_call_id === cid),
          timings: data.tools.filter((t) => t.调用ID === cid),
        }
      : await api('call', { run_id: data.run.run_id, call_id: cid });
    if (dest.isConnected) dest.innerHTML = toolHtml(result, cid, selected);
  } catch (e) {
    dest.textContent = e.message;
  }
}
function modelTools(row, record) {
  const ids = record?.output_summary?.tool_call_ids;
  if (Array.isArray(ids)) return ids.map((id) => ({ id, label: '模型请求的工具' }));
  const items = data.timeline.filter(
    (r) => r.执行方 === '主' && ['调用', '异常', '慢调用', '重试'].includes(r.重点),
  );
  const index = items.indexOf(row);
  if (index < 0) return [];
  const related = [];
  for (const direction of [1, -1]) {
    for (let i = index + direction; items[i] && items[i].动作 !== '模型'; i += direction) {
      if (idOf(items[i]))
        related.push({
          id: idOf(items[i]),
          label: (direction > 0 ? '后续' : '此前') + '工具 · ' + items[i].动作,
        });
    }
  }
  return related;
}
async function loadDetail(dest, row, eventId, cid) {
  let detail = {},
    html = '';
  if (eventId && !demo) {
    try {
      detail = await api('detail', { run_id: data.run.run_id, event_id: eventId });
    } catch (e) {
      html += hint(e.message);
    }
  }
  if (!dest.isConnected) return;
  const record = detail.record,
    input = record?.input_summary,
    output = record?.output_summary;
  const child =
    input?.task_id ||
    input?.agent === 'subagent' ||
    (row.执行方 && row.执行方 !== '主') ||
    (eventId && !record && row.执行方或任务ID && row.执行方或任务ID !== 'main');
  const model = record?.event_name === 'model.call' || row.动作 === '模型' || row.详情?.模型调用;
  if (record?.error || output?.upstream_error)
    html += section('调用错误', record.error || output.upstream_error);
  let tools = [];
  if (model) {
    const timings = [
      ['请求发出', output?.request_sent_ms],
      ['收到响应头', output?.response_headers_ms],
      ['首个响应体', output?.first_body_ms],
      [
        '首个有效块',
        output?.first_chunk_ms ?? (row.首个有效块前秒 != null ? Math.round(row.首个有效块前秒 * 1000) : null),
      ],
      ['完成计时', record?.duration_ms ?? (row.耗时秒 != null ? Math.round(row.耗时秒 * 1000) : null)],
    ].filter(([, v]) => v != null);
    if (timings.length)
      html +=
        '<h3>调用计时 · 相对起点</h3><div class="timing-grid">' +
        timings
          .map(([label, ms]) => '<div><small>' + label + '</small><b>' + num(ms) + ' ms</b></div>')
          .join('') +
        '</div>';
    html += '<p class="detail-note">计时日志未保存单次模型请求和回复的完整正文。</p>';
    const timelineRow =
      data.timeline.find((r) => eventId && String(r.关联ID).split(' ')[0] === String(eventId)) || row;
    if (!child) tools = modelTools(timelineRow, record);
    if (tools.length && !Array.isArray(output?.tool_call_ids))
      html += hint('以下工具与本次模型调用时间相邻，仅供对照，无法据此确认调用关系。');
    if (!tools.length && !child) html += '<p class="muted">未找到关联工具请求。</p>';
  } else {
    const toolId = input?.tool_call_id || cid;
    if (toolId && !child) tools = [{ id: toolId, label: '' }];
  }
  if (child && (model || input?.tool_call_id || idOf(row)))
    html += hint('子任务独立计时，不使用主任务同 ID 的工具事件。');
  const seen = new Set();
  tools = tools.filter((t) => {
    if (typeof t.id !== 'string' || !t.id || seen.has(t.id)) return false;
    seen.add(t.id);
    return true;
  });
  const selected = row.序号 ?? row.详情?.序号 ?? row.sequence ?? row.关联ID?.match(/^SSE#(\d+)/)?.[1];
  html += tools
    .map(
      (t, i) =>
        '<section class="tool-trace">' +
        (t.label ? '<h3>' + esc(t.label) + '</h3>' : '') +
        '<div class="trace-body">' +
        (i < 2
          ? '正在加载…'
          : '<button data-load-tool="' + esc(t.id) + '">查看输入与输出 · ' + esc(short(t.id)) + '</button>') +
        '</div></section>',
    )
    .join('');
  if (model) {
    html += '<h3>本轮对话 <small>整个 Run 的消息</small></h3>';
    if (detail.warnings?.length) html += hint('读取 agent_messages 失败。' + detail.warnings.join(' '));
    if (!detail.messages?.length) html += '<p class="muted">未获取到本轮用户输入或助手回复。</p>';
    for (const m of detail.messages || []) {
      const blocks = parsed(m.payload);
      const value = Array.isArray(blocks)
        ? blocks.map((b) => (b?.type === 'text' ? b.text : JSON.stringify(b, null, 2))).join('\n')
        : blocks;
      html += section(
        (m.role === 'user' ? '用户输入' : '助手回复') + (m.truncated ? ' · 已截断' : ''),
        value,
      );
    }
  }
  if (record) {
    if (!model && !tools.length) {
      if (input) html += section('输入摘要', input);
      if (output) html += section('输出摘要', output);
    }
    html += fold('日志摘要与请求 ID · #' + record.id, pretty(record));
  }
  dest.innerHTML = html;
  dest.querySelectorAll('.trace-body').forEach((el, i) => {
    if (i < 2) loadTool(el, tools[i].id, selected);
  });
}

function kind(row) {
  if (row.重点 === '异常' || ['failed', 'timeout', 'error'].includes(row.状态)) return '异常';
  if (row.重点 === '排队') return '排队';
  if (row.动作 === '模型') return '模型';
  if (row.动作 === '委派 task') return '委派';
  if (['步骤', '阶段', '事件'].includes(row.重点)) return '步骤';
  return '工具';
}
function duration(row) {
  if (row.耗时秒 != null) return row.耗时秒;
  if (row.重点 === '排队') {
    const child = childByID.get(row.关联ID);
    if (child) return child.详情.排队秒;
  }
  if (row.重点 === '排队' || row.状态 === 'running') return Math.max(0, data.run.seconds - row.第几秒);
  return 0;
}
function waterfall() {
  const total = Math.max(data.run.seconds, 0.001),
    rows = data.timeline;
  if (!rows.length) return empty('没有可用时间线。请检查数据表和计时记录。');
  const groups = new Map([['主', []]]);
  const tasks = new Map(children().map((t) => [t.执行方, t]));
  for (const row of rows) {
    if (
      ['阶段', '子任务', '终点'].includes(row.重点) ||
      ['run.execution', 'run.first_text', 'plan.step'].some((s) => row.动作?.startsWith(s))
    )
      continue;
    if (!groups.has(row.执行方)) groups.set(row.执行方, []);
    groups.get(row.执行方).push(row);
  }
  const tick = Array.from(
    { length: 6 },
    (_, i) =>
      '<span class="tick" style="left:' + i * 20 + '%">' + num(+((total * i) / 5).toFixed(2)) + 's</span>',
  ).join('');
  const pos = (a, d) => {
    const start = Math.max(0, Math.min(99.8, (100 * a) / total));
    return 'left:' + start + '%;width:' + Math.max(0, Math.min(100 - start, (100 * d) / total)) + '%;';
  };
  let html =
    '<div class="scroll"><div class="chart" style="width:' +
    zoom * 100 +
    '%"><div class="track axis"><span>执行方</span><div class="lane">' +
    tick +
    '</div></div>';
  for (const [name, items] of groups) {
    const task = tasks.get(name);
    const ends = [];
    let bars =
      task && task.状态 !== 'pending'
        ? '<div class="band" style="' + pos(task.第几秒, duration(task)) + '"></div>'
        : '';
    for (const row of items) {
      const a = row.第几秒,
        d = duration(row),
        color = kind(row);
      let level = ends.findIndex((end) => end <= a);
      if (level < 0) level = ends.length;
      ends[level] = a + Math.max(total * 0.003, d);
      const title =
        name + ' · ' + row.动作 + ' · +' + sec(a) + ' · ' + (row.耗时秒 == null ? '未结束或无计时' : sec(d));
      bars +=
        '<button' +
        link(row, title) +
        ' aria-label="' +
        esc(title) +
        '" class="bar ' +
        (row.重点 === '重试' ? 'retry' : '') +
        (row.耗时秒 == null ? ' live' : '') +
        '" style="--bar:' +
        palette[color] +
        ';top:' +
        (9 + level * 23) +
        'px;' +
        pos(a, d) +
        '">' +
        (d / total > 0.1 ? sec(d) : '') +
        '</button>';
    }
    html +=
      '<div class="track"><div class="track-name"><b>' +
      esc(name === '主' ? '主 Agent' : name) +
      '</b><em>' +
      esc(task?.动作 || '') +
      '</em></div><div class="lane" style="height:' +
      Math.max(38, 14 + ends.length * 23) +
      'px">' +
      bars +
      '</div></div>';
  }
  return html + '</div></div>';
}
function timelineRows() {
  const q = term.toLowerCase();
  const rows = data.timeline.filter(
    (r) =>
      (focus === 'all' ||
        (focus === 'phase' ? r.重点 === '阶段' : ['慢调用', '异常', '重试', '排队'].includes(r.重点))) &&
      (!actor || r.执行方 === actor) &&
      (!q || JSON.stringify(r).toLowerCase().includes(q)),
  );
  return table(
    ['时间 / 北京', '相对时间', '执行方', '动作', '类型', '状态', '耗时', '首块耗时', '说明'],
    rows.map((r) => [
      r,
      mono(r.开始或事件时间),
      mono('+' + num(r.第几秒) + 's'),
      esc(r.执行方),
      '<b>' + esc(r.动作) + '</b>',
      tag(r.重点),
      tag(r.状态),
      mono(sec(r.耗时秒)),
      mono(sec(r.首个有效块前秒)),
      esc(r.说明 || '—'),
    ]),
  );
}
let chartRefs = 0,
  zoom = 1,
  repeatsOnly = false;
function timeline() {
  const legend =
    '<div class="legend">' +
    Object.entries(palette)
      .map(([name, color]) => '<span><b style="background:' + color + '"></b>' + name + '</span>')
      .join('') +
    '</div>';
  const filters =
    '<div class="filters"><div class="seg">' +
    [
      ['all', '全部'],
      ['focus', '重点'],
      ['phase', '阶段'],
    ]
      .map(
        ([k, v]) =>
          '<button data-focus="' + k + '" class="' + (k === focus ? 'active' : '') + '">' + v + '</button>',
      )
      .join('') +
    '</div>' +
    '<select id="actor" aria-label="筛选执行方"><option value="">全部执行方</option>' +
    [...new Set(data.timeline.map((r) => r.执行方))]
      .map((a) => '<option ' + (a === actor ? 'selected' : '') + '>' + esc(a) + '</option>')
      .join('') +
    '</select>' +
    '<label class="search">' +
    icon('search') +
    '<input type="search" id="term" placeholder="筛选动作、ID、说明" value="' +
    esc(term) +
    '"></label></div>';
  const chart = data.legacy ? '' : waterfall();
  chartRefs = refs.length;
  return (
    (data.legacy
      ? ''
      : panel(
          '执行瀑布图',
          chart,
          '<div class="tools">' +
            legend +
            '<select id="zoom" aria-label="时间轴缩放">' +
            [1, 2, 4, 8]
              .map(
                (z) => '<option value="' + z + '" ' + (zoom === z ? 'selected' : '') + '>' + z + '×</option>',
              )
              .join('') +
            '</select></div>',
          '点击色块查看调用详情。委派时长包含子任务等待和执行，平行区间不能相加。',
        )) +
    panel(
      '事件明细<small>' + num(data.timeline.length) + ' 条</small>',
      '<div id="timelineRows">' + timelineRows() + '</div>',
      filters,
    )
  );
}
function childView() {
  const rows = byGroup('03 子任务');
  if (data.warnings['diagnose_run.sql']) return empty('子任务汇总查询不可用。');
  const intervals = rows
    .filter((r) => r.详情.执行秒 != null)
    .flatMap((r) => {
      const t = Date.parse(r.北京时间 + '+08:00') / 1000 + r.详情.排队秒;
      return [
        [t, 1],
        [t + r.详情.执行秒, -1],
      ];
    })
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  let peak = 0,
    current = 0;
  for (const [, delta] of intervals) peak = Math.max(peak, (current += delta));
  return (
    panel(
      '子任务调度<small>峰值并行 ' +
        num(peak) +
        ' 个 · 当前排队 ' +
        rows.filter((r) => r.状态 === 'pending').length +
        ' 个</small>',
      table(
        ['子任务', '角色', '状态', '创建时间', '排队', '执行', '总耗时', '模型', '工具', '重试', '最后阶段'],
        rows.map((r) => {
          const d = r.详情;
          return [
            r,
            mono(r.执行方或任务ID),
            esc(r.项目),
            tag(r.状态),
            mono(when(r.北京时间)),
            sec(d.排队秒),
            sec(d.执行秒),
            sec(r.秒),
            num(d.模型次数),
            num(d.工具次数),
            num(d.重试次数),
            esc(d.最后阶段 || '—'),
          ];
        }),
        '未记录子任务。',
      ),
    ) + panel('并行区间', waterfall(), '', '峰值按已开始的子任务区间计算，包含等待模型和工具的时间。')
  );
}
function repeatView() {
  const list = data.repeat;
  const baseline = list[base] || list[0];
  const counts = new Map();
  for (const r of list) if (r.命令组 != null) counts.set(r.命令组, (counts.get(r.命令组) || 0) + 1);
  const equal = (a, b) =>
    a == null || b == null ? '—' : a === b ? tag('相同') : '<span style="color:#b76018">不同</span>';
  const picker = list.length
    ? '<label class="filters">对比基准<select id="base">' +
      list
        .map(
          (r, i) =>
            '<option value="' +
            i +
            '" ' +
            (r === baseline ? 'selected' : '') +
            '>事件 #' +
            num(r.序号) +
            '</option>',
        )
        .join('') +
      '</select></label>'
    : '';
  const toolCounts = new Map();
  for (const t of data.tools) if (t.调用ID) toolCounts.set(t.调用ID, (toolCounts.get(t.调用ID) || 0) + 1);
  const rows = list
    .filter((r) => !repeatsOnly || counts.get(r.命令组) > 1)
    .map((r) => {
      const count = data.warnings['run_tool_loops.sql'] || !r.调用ID ? null : toolCounts.get(r.调用ID) || 0;
      return [
        r,
        mono('#' + r.序号),
        mono(r.命令预览),
        num(counts.get(r.命令组)),
        equal(r.参数组, baseline.参数组),
        equal(r.返回组, baseline.返回组),
        tag(r.回调状态.replace('tool.call.', '')),
        num(count),
        r.同ID请求数 > 1 ? tag('ID 复用') : mono(r.调用ID),
        esc(r.返回预览),
      ];
    });
  return (
    panel(
      'Shell 请求对照<small>' + list.length + ' 条 execute · ' + repeatCount() + ' 组重复命令</small>',
      table(
        [
          '序号',
          '命令预览',
          '同命令请求',
          '参数对比',
          '结果对比',
          '回调',
          '同 ID 计时行',
          '调用 ID',
          '返回预览',
        ],
        rows,
        repeatsOnly ? '没有重复命令。' : '本次运行没有 execute 流事件。',
      ),
      '<div class="tools"><label class="check"><input id="repeatsOnly" type="checkbox" ' +
        (repeatsOnly ? 'checked' : '') +
        '>仅显示重复</label>' +
        picker +
        '</div>',
      '按完整参数和返回值比对，预览会截短。流开始数和框架计时行数都不能单独证明远端写入次数。ID 复用时请核对原始事件。',
    ) +
    panel(
      '主任务工具顺序',
      table(
        [
          '次序',
          '开始',
          '工具',
          '命令或参数',
          '同命令次数',
          '连续相同',
          '参数组',
          '返回组',
          '耗时',
          '回调',
          '调用 ID',
        ],
        data.tools.map((r) => [
          r,
          r.工具次序,
          mono(r.开始),
          esc(r.工具),
          mono(r.命令或参数预览),
          num(r.同命令总次数),
          r.连续相同次数 >= 3 ? tag('连续 ' + r.连续相同次数 + ' 次') : num(r.连续相同次数),
          num(r.参数编号),
          num(r.返回编号),
          sec(r.工具毫秒 == null ? null : r.工具毫秒 / 1000),
          tag(r.回调.replace('tool.call.', '')),
          mono(r.调用ID),
        ]),
      ),
      '',
      '按工具开始时间排序。连续相同要求相邻工具名、完整参数和成功返回值一致。计时可能在运行收尾时才写入。',
    )
  );
}
const records = (rows) =>
  table(
    ['北京时间', '执行方', '项目', '状态', '耗时', '详情'],
    rows.map((r) => [
      r,
      mono(when(r.北京时间)),
      esc(r.执行方或任务ID),
      esc(r.项目),
      tag(r.状态),
      mono(sec(r.秒)),
      esc(r.详情?.错误 || JSON.stringify(r.详情)),
    ]),
  );
function performanceView() {
  const bars = byGroup('04')
    .map(
      (r) =>
        '<div class="coverage"><span>' +
        esc(r.项目) +
        '</span><div class="meter"><div style="width:' +
        Math.max(0, Math.min(100, Number(r.详情.占主任务百分比) || 0)) +
        '%"></div></div><span class="num mono">' +
        sec(r.秒) +
        ' · ' +
        num(r.详情.占主任务百分比) +
        '%</span></div>',
    )
    .join('');
  return (
    panel('耗时覆盖', bars || empty('没有可用计时区间。'), '', '同类并行区间已合并，不同类别可以相互重叠。') +
    panel(
      '累计工作量',
      table(
        ['角色', '调用', '次数', '累计耗时', '平均', '最慢', '平均首块', '失败或超时', '重试', '退避'],
        byGroup('05').map((r) => {
          const d = r.详情;
          return [
            r,
            esc(r.执行方或任务ID),
            esc(r.项目),
            num(d.次数),
            sec(r.秒),
            sec(d.平均秒),
            sec(d.最慢秒),
            sec(d.平均首包秒),
            num(d.失败或超时),
            num(d.重试请求数),
            sec(d.累计退避秒),
          ];
        }),
      ),
    ) +
    panel('最慢调用', records(byGroup('06'))) +
    panel('最后调用', records(byGroup('07'))) +
    panel('执行阶段', records(byGroup('03 阶段')))
  );
}
function errorView() {
  return (
    (data.run.error ? panel('运行错误', pretty(data.run.error)) : '') +
    panel(
      '异常记录',
      records(errors()),
      '',
      '同一故障可同时产生工具、流事件和 API 记录。点击行查看错误内容与后续重试。',
    ) +
    panel(
      '模型重试',
      table(
        ['开始', '执行方', '状态', '耗时', '首块', '关联 ID', '说明'],
        data.timeline
          .filter((r) => r.动作 === '模型' && isRetry(r))
          .map((r) => [
            r,
            mono(r.开始或事件时间),
            esc(r.执行方),
            tag(r.状态),
            sec(r.耗时秒),
            sec(r.首个有效块前秒),
            mono(r.关联ID),
            esc(r.说明),
          ]),
      ),
    )
  );
}
async function loadEvents() {
  if (demo || eventBusy || !eventMore || !data) return;
  const ticket = revision;
  const scrollTop = $('view').querySelector('.table-box')?.scrollTop || 0;
  eventBusy = true;
  eventError = '';
  render();
  try {
    const res = await api('events', { run_id: data.run.run_id, after: events.at(-1)?.sequence || 0 });
    if (ticket !== revision) return;
    events.push(...res.rows);
    eventMore = res.more;
  } catch (e) {
    if (ticket === revision) eventError = e.message;
  } finally {
    if (ticket === revision) {
      eventBusy = false;
      if (tab === 'events') {
        render();
        const box = $('view').querySelector('.table-box');
        if (box) box.scrollTop = scrollTop;
      }
    }
  }
}
function eventView() {
  return panel(
    '原始流事件<small>' + events.length + ' 条已加载</small>',
    (eventError ? empty(eventError) : '') +
      table(
        ['序号', '落库时间', '事件', '内容预览'],
        events.map((r) => [
          r,
          mono('#' + r.sequence),
          mono(when(r.created_at)),
          esc(r.event),
          mono(r.payload),
        ]),
        eventBusy ? '查询中…' : '没有更多事件。',
      ) +
      (eventMore
        ? '<div class="empty"><button id="loadMore" ' +
          (eventBusy ? 'disabled' : '') +
          '>继续加载 50 条</button></div>'
        : ''),
    '',
    '按事件序号排列，点击查看内容。单条最多显示 16,000 个字符。',
  );
}
function render() {
  refs = [];
  const counts = { children: byGroup('03 子任务').length, errors: errors().length, repeat: repeatCount() };
  $('tabs').innerHTML = Object.entries(modes)
    .map(
      ([k, v]) =>
        '<button data-tab="' +
        k +
        '" class="' +
        (tab === k ? 'active' : '') +
        '">' +
        v +
        (counts[k] ? '<span class="count">' + counts[k] + '</span>' : '') +
        '</button>',
    )
    .join('');
  $('view').innerHTML = {
    timeline,
    children: childView,
    performance: performanceView,
    repeat: repeatView,
    errors: errorView,
    events: eventView,
  }[tab]();
}
let period = 'day',
  customDates = false,
  statsTicket = 0;
const isoDay = (d) => d.toISOString().slice(0, 10);
function setStatsDates(today) {
  const start = new Date(today);
  if (period === 'month') start.setUTCMonth(start.getUTCMonth() - 11, 1);
  else if (period === 'week') start.setUTCDate(start.getUTCDate() - 77 - ((start.getUTCDay() + 6) % 7));
  else start.setUTCDate(start.getUTCDate() - 29);
  $('statsStart').value = isoDay(start);
  $('statsEnd').value = today;
}
function periodLabel(day, query) {
  if (query.period === 'day') return day;
  if (query.period === 'month') return day.slice(0, 7);
  const monday = new Date(day);
  monday.setUTCDate(monday.getUTCDate() - ((monday.getUTCDay() + 6) % 7));
  const first = isoDay(monday);
  monday.setUTCDate(monday.getUTCDate() + 6);
  const last = isoDay(monday);
  return (first < query.start ? query.start : first) + ' 至 ' + (last > query.end ? query.end : last);
}
function rate(success, failed) {
  return success + failed ? ((100 * success) / (success + failed)).toFixed(2) + '%' : '—';
}
function paintStats(rows, query) {
  const success = rows.reduce((n, r) => n + r.success, 0);
  const failed = rows.reduce((n, r) => n + r.failed, 0);
  const metrics = [
    ['成功对话', num(success), 'success'],
    ['失败对话', num(failed), 'failed'],
    ['成功率', rate(success, failed), ''],
  ];
  const summary = metrics
    .map(
      ([name, value, cls]) =>
        `<div class="metric ${cls}"><div class="row">${name}</div><strong>${value}</strong></div>`,
    )
    .join('');
  const body = rows
    .map((r) => {
      const pct = rate(r.success, r.failed);
      return `<tr><td>${esc(periodLabel(r.period, query))}</td>
      <td>${num(r.success)}</td><td>${num(r.failed)}</td>
      <td><div class="rate"><span><b style="width:${pct}"></b></span>${pct}</div></td></tr>`;
    })
    .join('');
  const breakdown = rows.length
    ? '<div class="table-box"><table><thead><tr><th>统计周期</th><th>成功数</th><th>失败数</th>' +
      '<th>成功率</th></tr></thead><tbody>' +
      body +
      '</tbody></table></div>'
    : empty('所选日期和用户范围内没有成功或失败的对话。');
  $('statsResult').innerHTML =
    '<div class="metrics">' +
    summary +
    '</div>' +
    panel(
      '周期明细',
      breakdown,
      '<small>' + esc(query.user_id || '全部用户') + ' · 共 ' + num(success + failed) + ' 轮</small>',
    );
}
async function loadStats() {
  const ticket = ++statsTicket;
  $('statsResult').innerHTML = empty('正在统计…');
  $('source').textContent = '正在查询…';
  try {
    if (demo && !sample) {
      const fixture = await (await fetch('/static/sample.json')).json();
      if (ticket !== statsTicket) return;
      sample = fixture;
    }
    if (!customDates) {
      setStatsDates(
        demo
          ? sample.run.created_at.slice(0, 10)
          : new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()),
      );
    }
    const query = {
      period,
      start: $('statsStart').value,
      end: $('statsEnd').value,
      user_id: $('statsUser').value.trim(),
    };
    if (!query.start || !query.end || query.start > query.end) {
      $('source').textContent = '';
      $('statsResult').innerHTML = hint('请选择有效的起止日期，开始日期不能晚于结束日期。');
      return;
    }
    let rows;
    if (demo) {
      const r = sample.run;
      const day = r.created_at.slice(0, 10);
      rows =
        (!query.user_id || query.user_id === r.user_id) && day >= query.start && day <= query.end
          ? [
              {
                period: day,
                success: Number(r.status === 'completed'),
                failed: Number(r.status === 'failed'),
              },
            ]
          : [];
    } else {
      rows = (await api('stats', query)).rows;
    }
    if (ticket !== statsTicket) return;
    $('source').textContent = demo ? '离线示例' : '已连接 · 只读';
    paintStats(rows, query);
  } catch (e) {
    if (ticket !== statsTicket) return;
    $('source').textContent = '统计失败';
    $('statsResult').innerHTML = hint(e.message);
  }
}
function activate(group, button) {
  for (const el of $(group).querySelectorAll('button')) {
    el.classList.toggle('active', el === button);
    el.setAttribute('aria-pressed', String(el === button));
  }
}
$('statsPage').onclick = () => {
  if (!$('statistics').hidden) return;
  activate('pages', $('statsPage'));
  $('runLayout').hidden = true;
  $('statistics').hidden = false;
  clearTimeout(timer);
  loadStats();
};
$('runPage').onclick = () => {
  if ($('statistics').hidden) return;
  activate('pages', $('runPage'));
  statsTicket++;
  $('statistics').hidden = true;
  $('runLayout').hidden = false;
  schedule();
  list(offset);
};
$('periods').onclick = (e) => {
  if (!e.target.dataset.period) return;
  period = e.target.dataset.period;
  activate('periods', e.target);
  loadStats();
};
$('statsStart').oninput = $('statsEnd').oninput = () => {
  customDates = true;
};
$('statsForm').onsubmit = (e) => {
  e.preventDefault();
  loadStats();
};
function exportReport() {
  const { events: ignored, run, ...snapshot } = data;
  const { session_title, user_input, input_truncated, ...runMetadata } = run;
  snapshot.run = runMetadata;
  if (!demo && !confirm('诊断快照包含用户 ID、错误、命令和输出预览，可能含有敏感业务内容。确认保存到本机？'))
    return;
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(snapshot, null, 2)], { type: 'application/json' }),
  );
  const a = document.createElement('a');
  a.href = url;
  a.download = (demo ? 'sample-' : '') + data.run.run_id + '.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
$('searchForm').onsubmit = (e) => {
  e.preventDefault();
  list();
};
$('search').oninput = () => {
  if (!$('search').value) list();
};
$('status').onchange = () => list();
$('userId').oninput = () => {
  if (!$('userId').value) list();
};
document.addEventListener('change', (e) => {
  const el = e.target;
  if (el.id === 'zoom') {
    zoom = Number(el.value);
    document.querySelector('.chart').style.width = zoom * 100 + '%';
  }
  if (el.id === 'repeatsOnly') {
    repeatsOnly = el.checked;
    render();
  }
  if (el.id === 'actor') {
    actor = el.value;
    render();
  }
  if (el.id === 'base') {
    base = Number(el.value);
    render();
  }
  if (el.id === 'auto') {
    auto = el.checked;
    schedule();
  }
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'term') {
    term = e.target.value;
    refs.length = chartRefs;
    $('timelineRows').innerHTML = timelineRows();
  }
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches('tr[data-info]')) e.target.click();
});
document.addEventListener('click', async (e) => {
  const el = e.target.closest('button,[data-info]');
  if (!el) return;
  const ds = el.dataset;
  if ('close' in ds) return el.closest('dialog').close();
  if ('loadTool' in ds) {
    el.disabled = true;
    return loadTool(el.parentElement, ds.loadTool);
  }
  if ('info' in ds) return details(refs[ds.info]);
  if ('run' in ds) return loadRun(recent[ds.run].run_id);
  if (ds.focus) {
    focus = ds.focus;
    return render();
  }
  if (ds.tab) {
    tab = ds.tab;
    render();
    if (tab === 'events' && !events.length) loadEvents();
    return;
  }
  switch (el.id) {
    case 'retryList':
      return list();
    case 'reload':
      return list(offset);
    case 'next':
      return list(offset + 30);
    case 'prev':
      return list(Math.max(0, offset - 30));
    case 'refresh':
      return loadRun(activeRun, true);
    case 'retry':
      return loadRun(activeRun);
    case 'export':
      return exportReport();
    case 'loadMore':
      return loadEvents();
    case 'copy':
      try {
        await navigator.clipboard.writeText(data.run.run_id);
        el.innerHTML = '已复制';
        setTimeout(() => {
          if (el.isConnected) el.innerHTML = esc(data.run.run_id) + icon('copy');
        }, 1200);
      } catch {
        notice('无法访问剪贴板，请选择运行 ID 手动复制。');
      }
  }
});
initialize();
