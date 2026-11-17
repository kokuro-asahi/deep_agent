export const DEFAULT_AGENT_ROLE = 'general_assistant';
export const EXAMPLE_PROMPT = '你是一个通用助手，帮助用户解答问题、整理资料、撰写内容和制定计划。回答清晰简洁，优先给出可用成果，并根据任务使用已启用的工具和技能。';
export const ROLES = [
  ['general_assistant', '通用助手'], ['enterprise_policy_advisor', '企业规章制度顾问'],
  ['子健diy', '子健diy'], ['', '自定义 Agent'], ['director', '导演创作助手'],
  ['cinematographer', '摄影指导'], ['art_director', '美术指导'],
  ['screenwriter', '编剧助手'], ['storyboard_artist', '分镜设计师'],
];
export const STATUS_LABELS = {
  idle: '等待提问', ready: '准备就绪', running: '正在查询', completed: '已完成',
  failed: '查询失败', unhealthy: '服务异常', offline: '服务未连接', signed_out: '请先登录',
};
const TOOL_PROGRESS = {
  write_todos: '正在整理执行计划…', bocha_search: '正在搜索网络资料…',
  search_enterprise_policy: '正在检索制度资料…', generate_image: '正在生成配图…',
  generate_ppt: '正在生成 PPT 和预览…', read_file: '正在读取参考资料…',
  task: '子 agent 正在执行，完成后自动汇总…',
  list_subagent_tasks: '正在查看后台任务…',
};
const emptyPlan = () => ({ todos: [], status: '', label: '正在处理请求…' });
const emptyAdmin = () => ({ open: false, loading: false, saving: false, users: [], total: 0,
  offset: 0, query: '', error: '', notice: '', revision: 0 });
const cancelled = () => new DOMException('请求已取消', 'AbortError');

export function normalizeTodos(todos) {
  return Array.isArray(todos) ? todos.filter((todo) => todo && typeof todo.content === 'string'
    && ['pending', 'in_progress', 'completed'].includes(todo.status)) : [];
}

export function planSummary(plan) {
  const { todos, status, label } = plan;
  if (!todos.length) return status === 'running' ? label : '';
  const completed = todos.filter((todo) => todo.status === 'completed').length;
  const progress = `已完成 ${completed}/${todos.length}`;
  if (status === 'failed') return `运行中断 · ${progress}`;
  if (status === 'completed') return completed === todos.length ? `任务已完成 · ${progress}`
    : `回答已结束 · 已确认完成 ${completed}/${todos.length}`;
  const current = todos.find((todo) => todo.status === 'in_progress');
  return progress + (status === 'running' && current ? ` · ${current.content}` : '');
}

// State contains data only. React owns every DOM node; epochs reject responses
// belonging to a previous account, conversation, or administrator dialog.
export function createWorkspace({ fetchImpl = (...args) => fetch(...args),
  requestFrame = (callback) => requestAnimationFrame(callback),
  cancelFrame = (id) => cancelAnimationFrame(id) } = {}) {
  let state = {
    user: null, checking: true, loginBusy: false, loginError: '', loggingOut: false,
    busy: false, status: 'signed_out', threadId: '', agentRole: DEFAULT_AGENT_ROLE,
    agentPrompt: '', runId: '-', skills: [], selectedSkills: [], skillsError: '',
    threads: [], threadsError: '', messages: [], plan: emptyPlan(),
    subtasks: [], subtaskError: '', subagentTypes: [], subagentsEnabled: false,
    settingsOpen: false, imageOpen: false, prompt: '', imageUrl: '', admin: emptyAdmin(),
  };
  const listeners = new Set();
  let authVersion = 0, viewVersion = 0, threadVersion = 0, accountVersion = 0, nextId = 0;
  let controller = null, frame = null, assistantId = null, pendingText = '', suppressText = false;
  let disposed = false;
  let subtaskRevision = 0;
  const progressTools = new Map();
  function set(patch) {
    if (disposed) return;
    state = { ...state, ...patch };
    listeners.forEach((listener) => listener());
  }
  function setAdmin(patch) { set({ admin: { ...state.admin, ...patch } }); }
  function validAuth(version) { if (disposed || version !== authVersion) throw cancelled(); }
  function append(message) {
    const id = ++nextId;
    set({ messages: [...state.messages, { id, ...message }] });
    return id;
  }
  function errorMessage(error) { return error?.message || String(error); }
  function stopRun() {
    viewVersion += 1;
    subtaskRevision += 1;
    controller?.abort();
    controller = null;
    if (frame !== null) cancelFrame(frame);
    frame = null; assistantId = null; pendingText = ''; suppressText = false;
    progressTools.clear();
  }
  function resetConversation() {
    stopRun();
    set({ threadId: '', agentRole: DEFAULT_AGENT_ROLE, runId: '-', messages: [],
      prompt: '', imageUrl: '', busy: false, plan: emptyPlan(), status: 'idle',
      subtasks: [], subtaskError: '' });
  }
  function requireLogin(message = '') {
    authVersion += 1; threadVersion += 1; accountVersion += 1;
    resetConversation();
    set({ user: null, checking: false, loginBusy: false, loggingOut: false,
      loginError: message, status: 'signed_out', agentPrompt: '', skills: [], selectedSkills: [],
      skillsError: '', threads: [], threadsError: '', settingsOpen: false, imageOpen: false, admin: emptyAdmin(),
      subagentTypes: [], subagentsEnabled: false });
  }
  async function request(path, options = {}, { allow401 = false } = {}) {
    const version = authVersion;
    const response = await fetchImpl(path, { credentials: 'same-origin', cache: 'no-store', ...options });
    validAuth(version);
    if (response.status === 401 && !allow401) {
      requireLogin(state.user ? '登录已过期或账号已停用，请重新登录。' : '');
      throw cancelled();
    }
    return { response, version };
  }
  async function readJson({ response, version }) {
    const text = await response.text();
    validAuth(version);
    let data;
    try { data = text ? JSON.parse(text) : {}; }
    catch { throw new Error(`服务响应异常（HTTP ${response.status}），请稍后重试`); }
    if (!response.ok) {
      const error = new Error(data.error?.message || `服务响应异常（HTTP ${response.status}）`);
      error.status = response.status; error.code = data.error?.code;
      throw error;
    }
    return data;
  }
  async function json(path, options, settings) { return readJson(await request(path, options, settings)); }
  const post = (body, method = 'POST') => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  async function loadSkills() {
    const version = authVersion;
    try {
      const data = await json('/v1/skills');
      const skills = data.skills || [];
      set({ skills, skillsError: '', selectedSkills: skills.filter((skill) => skill.enabled_by_default).map((skill) => skill.id) });
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError') set({ skillsError: `技能列表加载失败：${errorMessage(error)}` });
    }
  }
  async function loadThreads() {
    if (!state.user || state.loggingOut) return;
    const version = authVersion, listVersion = ++threadVersion;
    try {
      const data = await json('/v1/threads/mine');
      if (listVersion === threadVersion) set({ threads: data.threads || [], threadsError: '' });
    } catch (error) {
      if (version === authVersion && listVersion === threadVersion && error.name !== 'AbortError')
        set({ threads: [], threadsError: '对话历史加载失败' });
    }
  }
  async function loadSubagents() {
    try {
      const data = await json('/v1/subagents');
      set({ subagentTypes: data.agents || [], subagentsEnabled: data.enabled === true });
    } catch (error) {
      if (error.name !== 'AbortError') set({ subtaskError: `子 agent 配置加载失败：${errorMessage(error)}` });
    }
  }
  async function refreshSubtasks() {
    if (!state.user || !state.threadId || state.loggingOut) return;
    const threadId = state.threadId, view = viewVersion, revision = ++subtaskRevision;
    try {
      const data = await json(`/v1/threads/${encodeURIComponent(threadId)}/subtasks`);
      if (view === viewVersion && revision === subtaskRevision && threadId === state.threadId)
        set({ subtasks: data.tasks || [], subtaskError: '' });
    } catch (error) {
      if (view === viewVersion && error.name !== 'AbortError') set({ subtaskError: `子任务加载失败：${errorMessage(error)}` });
    }
  }
  async function checkHealth() {
    const version = authVersion;
    try {
      const response = await fetchImpl('/health');
      if (version === authVersion && state.user && !state.busy) set({ status: response.ok ? 'ready' : 'unhealthy' });
    } catch {
      if (version === authVersion && state.user && !state.busy) set({ status: 'offline' });
    }
  }
  async function enterWorkspace(user) {
    authVersion += 1;
    resetConversation();
    set({ user, checking: false, loginBusy: false, loginError: '', loggingOut: false, status: 'ready' });
    await Promise.all([loadSkills(), loadThreads(), checkHealth(), loadSubagents()]);
  }
  async function start() {
    const version = authVersion;
    try {
      const user = await json('/v1/auth/me');
      await enterWorkspace(user);
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError') requireLogin('暂时无法检查登录状态，请重新登录或稍后重试。');
    }
  }
  async function login(username, password) {
    if (state.loginBusy || state.checking) return;
    const version = authVersion;
    set({ loginBusy: true, loginError: '' });
    try {
      const data = await json('/v1/auth/login', post({ username: username.trim(), password }), { allow401: true });
      await enterWorkspace(data.user);
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError') set({ loginBusy: false, loginError: errorMessage(error) });
    }
  }
  async function logout() {
    if (!state.user || state.loggingOut) return;
    const version = authVersion;
    set({ loggingOut: true });
    resetConversation();
    try { await json('/v1/auth/logout', { method: 'POST' }); requireLogin(); }
    catch (error) {
      if (version === authVersion && error.name !== 'AbortError') append({ role: 'error', text: `退出失败：${errorMessage(error)}` });
    } finally { if (version === authVersion) set({ loggingOut: false }); }
  }
  function flushAssistant() {
    if (frame !== null) cancelFrame(frame);
    frame = null;
    if (!pendingText) return;
    const text = pendingText; pendingText = '';
    if (assistantId === null) assistantId = append({ role: 'assistant', text });
    else set({ messages: state.messages.map((message) => message.id === assistantId
      ? { ...message, text: message.text + text } : message) });
  }
  function finishAssistant() { flushAssistant(); assistantId = null; }
  function appendDelta(text) {
    if (!text || suppressText) return;
    pendingText += text;
    if (frame === null) frame = requestFrame(flushAssistant);
  }
  function setPlan(todos, status = '') {
    if (status !== 'running') progressTools.clear();
    set({ plan: { ...state.plan, todos: normalizeTodos(todos), status } });
  }
  function toolProgress(data, status) {
    const key = data.tool_call_id || data.tool_type || 'tool';
    if (status === 'running') progressTools.set(key, TOOL_PROGRESS[data.tool_type] || '正在执行工具…');
    else progressTools.delete(key);
    set({ plan: { ...state.plan, label: progressTools.size ? [...new Set(progressTools.values())].join(' · ')
      : status === 'failed' ? '工具执行失败，正在处理…' : '工具已完成，正在继续处理…' } });
  }
  function applyRunMeta(data) {
    set({ runId: data.run_id || state.runId, threadId: data.thread_id || state.threadId });
    if (data.thread_id) void loadThreads();
  }
  function handleEvent(event, data) {
    if (event === 'run.started') {
      progressTools.clear();
      set({ plan: { ...emptyPlan(), status: 'running' }, status: 'running' });
      applyRunMeta(data);
    } else if (event === 'plan.updated') {
      if (data.thread_id && data.thread_id !== state.threadId) return;
      setPlan(data.todos, 'running');
    } else if (event === 'message.delta') {
      if (!progressTools.size && data.text && state.plan.label !== '正在生成回复…')
        set({ plan: { ...state.plan, label: '正在生成回复…' } });
      appendDelta(data.text || '');
    } else if (event.startsWith('tool.call.')) {
      finishAssistant();
      const status = { started: 'running', completed: 'completed', failed: 'failed' }[event.split('.').pop()];
      if (!status) return;
      toolProgress(data, status);
      if (event === 'tool.call.started' && data.tool_type === 'generate_ppt') suppressText = false;
      if (data.tool_type === 'write_todos') return;
      const key = data.tool_call_id || data.tool_type || 'unknown_tool';
      const previous = state.messages.find((message) => message.toolKey === key);
      if (previous) set({ messages: state.messages.map((message) => message === previous
        ? { ...message, data: { ...message.data, ...data }, status } : message) });
      else append({ role: 'tool', toolKey: key, data, status });
    } else if (event === 'artifact.created') {
      finishAssistant();
      append({ role: 'assistant', text: '', artifacts: [data.artifact] });
      const delegated = state.messages.some((message) => message.toolKey === data.tool_call_id && message.data?.tool_type === 'task');
      if (data.artifact?.type === 'image' && !delegated) suppressText = true;
      if (data.artifact?.type === 'file') suppressText = false;
    } else if (event === 'run.completed' || event === 'run.failed') {
      finishAssistant();
      const status = event === 'run.completed' ? 'completed' : 'failed';
      setPlan(data.todos || state.plan.todos, status);
      applyRunMeta(data);
      set({ status });
      if (status === 'failed') append({ role: 'error', text: data.error?.message || 'run failed' });
    }
  }
  function parseEvent(raw) {
    const lines = raw.split('\n');
    const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim();
    const data = lines.filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart()).join('\n');
    if (event && data) handleEvent(event, JSON.parse(data));
  }
  async function runStream(body, view) {
    const { response, version } = await request('/v1/runs', { ...post(body), signal: controller.signal });
    if (view !== viewVersion) throw cancelled();
    if (!response.ok || !response.body) {
      await readJson({ response, version });
      throw new Error('服务器没有返回对话内容');
    }
    // Retain a trailing CR across chunks so split CRLF pairs remain valid.
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = '';
    try {
      while (true) {
        const { done, value } = await reader.read();
        validAuth(version);
        if (view !== viewVersion) throw cancelled();
        buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n');
        let boundary;
        while ((boundary = buffer.indexOf('\n\n')) !== -1) {
          const raw = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
          parseEvent(raw);
        }
        if (done) break;
      }
      if (buffer.trim()) parseEvent(buffer);
      if (state.status === 'running') throw new Error('连接已中断，请重试或查看对话历史。');
    } finally {
      try { await reader.cancel(); } catch { /* The request may already be aborted. */ }
      reader.releaseLock();
    }
  }
  async function send() {
    if (!state.user || state.busy || state.loggingOut) return;
    const text = state.prompt.trim(), imageUrl = state.imageUrl.trim();
    if (!text && !imageUrl) return;
    if (!state.threadId.trim() && !state.agentRole && !state.agentPrompt.trim()) {
      append({ role: 'error', text: '新会话使用 custom prompt 时，需要填写 Agent Prompt' }); return;
    }
    const body = { thread_id: state.threadId.trim() || null, stream: true, content: [] };
    if (text) body.content.push({ type: 'text', text });
    if (imageUrl) body.content.push({ type: 'image', url: imageUrl, mime_type: 'image/png', file_name: imageUrl.split('/').pop() || 'image.png' });
    if (!body.thread_id) {
      body.agent_role = state.agentRole || null;
      if (!body.agent_role) body.agent_prompt = state.agentPrompt.trim();
      body.active_skill_ids = [...state.selectedSkills];
    }
    const view = ++viewVersion;
    finishAssistant(); suppressText = false; progressTools.clear();
    append({ role: 'user', text: [text, imageUrl && `[image] ${imageUrl}`].filter(Boolean).join('\n') });
    set({ busy: true, status: 'running', prompt: '', imageUrl: '', plan: { ...emptyPlan(), status: 'running' } });
    controller = new AbortController();
    try { await runStream(body, view); }
    catch (error) {
      if (view === viewVersion && error.name !== 'AbortError') {
        finishAssistant(); setPlan(state.plan.todos, 'failed');
        append({ role: 'error', text: errorMessage(error) }); set({ status: 'failed' });
      }
    } finally {
      if (view === viewVersion) { finishAssistant(); controller = null; set({ busy: false }); }
    }
  }
  function structuredMessage(role, blocks) {
    const hideText = role === 'assistant' && blocks.some((block) => block.type === 'image')
      && !blocks.some((block) => block.type === 'file');
    return { id: ++nextId, role, text: hideText ? '' : blocks.filter((block) => block.type === 'text').map((block) => block.text).join('\n'),
      artifacts: blocks.filter((block) => ['image', 'file'].includes(block.type)) };
  }
  async function openThread(thread) {
    if (!state.user || state.loggingOut) return;
    stopRun(); const view = viewVersion;
    set({ threadId: thread.thread_id, agentRole: thread.agent_role || '', busy: false,
      runId: '-', messages: [], plan: emptyPlan(), prompt: '', imageUrl: '', status: 'idle',
      subtasks: [], subtaskError: '' });
    try {
      const data = await json(`/v1/threads/${encodeURIComponent(thread.thread_id)}/messages?page=1&page_size=100`);
      if (view !== viewVersion) return;
      const messages = [...(data.messages || [])].reverse().flatMap((conversation) => ['user', 'assistant']
        .filter((role) => conversation[role]?.content?.length)
        .map((role) => structuredMessage(role, conversation[role].content)));
      set({ messages, status: data.run_status || 'idle' });
      setPlan(data.todos || [], data.run_status || '');
    } catch (error) {
      if (view === viewVersion && error.name !== 'AbortError') append({ role: 'error', text: `历史消息加载失败：${errorMessage(error)}` });
    }
  }
  function handleAccountError(error) {
    if (error.status === 403 && error.code === 'ACCESS_DENIED') {
      accountVersion += 1;
      set({ user: { ...state.user, is_admin: false }, admin: emptyAdmin() });
      append({ role: 'error', text: '管理员权限已取消，无法继续管理账号。' });
    } else setAdmin({ error: errorMessage(error) });
  }
  async function loadAccounts(offset = state.admin.offset, query = state.admin.query) {
    if (!state.user?.is_admin || !state.admin.open || state.admin.saving) return;
    const version = authVersion, requestVersion = ++accountVersion;
    setAdmin({ loading: true, error: '', offset, query });
    try {
      const params = new URLSearchParams({ q: query, limit: '20', offset: String(offset) });
      const data = await json(`/v1/admin/users?${params}`);
      if (requestVersion === accountVersion && state.admin.open) setAdmin({ users: data.users || [], total: data.total || 0 });
    } catch (error) {
      if (version === authVersion && requestVersion === accountVersion && state.admin.open && error.name !== 'AbortError') {
        setAdmin({ users: [], total: 0 }); handleAccountError(error);
      }
    } finally { if (requestVersion === accountVersion && state.admin.open) setAdmin({ loading: false }); }
  }
  async function saveAccount(values, userId) {
    if (!state.user?.is_admin || !state.admin.open || state.admin.saving || state.admin.loading) return;
    const version = authVersion, dialogVersion = accountVersion;
    setAdmin({ saving: true, error: '', notice: '' });
    try {
      const account = await json(userId ? `/v1/admin/users/${encodeURIComponent(userId)}` : '/v1/admin/users', post(values, userId ? 'PATCH' : 'POST'));
      if (version !== authVersion || !state.admin.open || dialogVersion !== accountVersion) return;
      if (account.user_id === state.user.user_id) {
        if (values.password) { requireLogin('密码已更新，请使用新密码重新登录。'); return; }
        set({ user: { user_id: account.user_id, username: account.username, access_level: account.access_level, is_admin: account.is_admin } });
      }
      setAdmin({ saving: false, notice: userId ? '账号已更新。' : '账号已创建。', revision: state.admin.revision + 1 });
      await loadAccounts(0, '');
    } catch (error) {
      if (version === authVersion && state.admin.open && dialogVersion === accountVersion && error.name !== 'AbortError') handleAccountError(error);
    } finally { if (version === authVersion && state.admin.open) setAdmin({ saving: false }); }
  }
  return {
    getSnapshot: () => state,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    start, login, logout, send, openThread, loadThreads, loadAccounts, saveAccount,
    refreshSubtasks,
    newThread() { if (state.user && !state.loggingOut) { resetConversation(); set({ selectedSkills: [] }); } },
    configure(patch) {
      const allowed = ['prompt', 'imageUrl', 'imageOpen', 'settingsOpen'];
      if (state.user && !state.loggingOut && !state.busy) allowed.push('threadId', 'agentRole', 'agentPrompt', 'selectedSkills');
      set(Object.fromEntries(Object.entries(patch).filter(([key]) => allowed.includes(key))));
    },
    openAdmin() {
      if (!state.user?.is_admin || state.loggingOut) return;
      set({ settingsOpen: false, admin: { ...emptyAdmin(), open: true } });
      void loadAccounts(0, '');
    },
    closeAdmin() { if (!state.admin.saving) { accountVersion += 1; set({ admin: emptyAdmin() }); } },
    dispose() { authVersion += 1; stopRun(); disposed = true; listeners.clear(); },
  };
}
