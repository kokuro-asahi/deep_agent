import { DRAMA_SKILL, dramaPrompt, isDramaThread, projectTitle, readProduction } from './drama.js';

export const DEFAULT_AGENT_ROLE = 'general_assistant';
export const CUSTOM_MODEL = '__custom_model__';
export const EXAMPLE_PROMPT = '你是一个通用助手，帮助用户解答问题、整理资料、撰写内容和制定计划。回答清晰简洁，优先给出可用成果，并根据任务使用已启用的工具和技能。';
export const ROLES = [
  ['general_assistant', '通用助手'], ['enterprise_policy_advisor', '企业规章制度顾问'],
  ['子健diy', '子健diy'], ['', '自定义 Agent'], ['director', '导演创作助手'],
  ['cinematographer', '摄影指导'], ['art_director', '美术指导'],
  ['screenwriter', '编剧助手'], ['storyboard_artist', '分镜设计师'],
];
export const STATUS_LABELS = {
  idle: '等待提问', ready: '准备就绪', running: '正在执行', completed: '已完成',
  cancelling: '正在停止', cancelled: '已停止',
  failed: '执行失败', unhealthy: '服务异常', offline: '服务未连接', signed_out: '请先登录',
};
const TOOL_PROGRESS = {
  write_todos: '正在整理执行计划…', bocha_search: '正在搜索网络资料…',
  review_storyboard_images: '正在审核分镜图…', submit_image_video: '正在提交视频任务…',
  get_video_status: '正在核对视频进度…', download_video: '正在下载视频片段…',
  search_enterprise_policy: '正在检索制度资料…', generate_image: '正在生成配图…',
  publish_sandbox_files: '正在交付生成文件…', read_file: '正在读取参考资料…',
  task: '子 agent 正在执行，完成后自动汇总…',
  list_subagent_tasks: '正在查看后台任务…',
};
const emptyPlan = () => ({ todos: [], status: '', label: '正在处理请求…' });
const emptyStudio = () => ({ studio: '', studioFolder: '', studioShot: '' });
const emptyAdmin = () => ({ open: false, loading: false, saving: false, users: [], total: 0,
  offset: 0, query: '', error: '', notice: '', revision: 0 });
const emptyThreadDeletion = () => ({ threadId: '', title: '', deleting: false, error: '' });
const emptyWorkspaceFiles = (open = false) => ({ open, path: '/workspace', entries: [], loading: false,
  error: '', enabled: true, initialized: false, loaded: false, nextCursor: null, refreshVersion: 0 });
const emptyFilePreview = () => ({ path: '', name: '', loading: false, error: '', data: null });
const emptySummaryHistory = (open = false) => ({ open, contextVersion: '', currentContextVersion: 1,
  entries: [], loading: false, loaded: false, error: '', nextCursor: null, refreshVersion: 0 });
const cancelled = () => new DOMException('请求已取消', 'AbortError');
const STREAM_INTERRUPTED = '进度连接已断开，任务仍在后台执行，正在重新连接…';
const MAX_ATTACHMENTS = 8, MAX_FILE_BYTES = 50 * 1024 * 1024, MAX_IMAGE_BYTES = 10 * 1024 * 1024;

export function normalizeTodos(todos) {
  return Array.isArray(todos) ? todos.filter((todo) => todo && typeof todo.content === 'string'
    && ['pending', 'in_progress', 'completed'].includes(todo.status)) : [];
}

export function planSummary(plan) {
  const { todos, status, label } = plan;
  if (status === 'cancelling') return '正在停止本轮任务…';
  if (status === 'cancelled') return todos.length
    ? `已停止 · 已完成 ${todos.filter((todo) => todo.status === 'completed').length}/${todos.length}` : '本轮已停止';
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
  cancelFrame = (id) => cancelAnimationFrame(id), reconnectDelay = 500 } = {}) {
  let state = {
    user: null, checking: true, loginBusy: false, loginError: '', loggingOut: false,
    busy: false, status: 'signed_out', threadId: '', agentRole: DEFAULT_AGENT_ROLE,
    agentPrompt: '', runId: '-', skills: [], selectedSkills: [], skillsError: '',
    models: [], selectedModel: '', modelsLoading: false, modelsError: '',
    customModel: '', modelBaseUrl: '', modelApiKey: '', modelError: '',
    thinkingMode: 'default', thinkingFormat: 'enable_thinking',
    threads: [], threadsError: '', messages: [], plan: emptyPlan(), ...emptyStudio(), threadLoading: false,
    threadDeletion: emptyThreadDeletion(),
    subtasks: [], subtaskError: '', subagentTypes: [], subagentsEnabled: false,
    workspaceFiles: emptyWorkspaceFiles(),
    filePreview: emptyFilePreview(),
    summaryHistory: emptySummaryHistory(),
    settingsOpen: false, imageOpen: false, prompt: '', imageUrl: '', admin: emptyAdmin(),
    attachments: [], attachmentError: '', streamError: '', cancelError: '', cancelBusy: false,
  };
  const listeners = new Set();
  let authVersion = 0, viewVersion = 0, threadVersion = 0, accountVersion = 0, nextId = 0;
  let controller = null, frame = null, assistantId = null, pendingText = '', suppressText = false;
  let submittedTiming = null;
  let disposed = false;
  let subtaskRevision = 0;
  let fileRevision = 0;
  let previewRevision = 0;
  let summaryRevision = 0;
  let uploadRevision = 0, activeUserMessageId = null;
  const uploadFiles = new Map();
  const progressTools = new Map();
  function set(patch) {
    if (disposed) return;
    if (patch.threadId !== undefined && patch.threadId !== state.threadId) {
      // Keep only the selection on this browser history entry, never message content.
      try {
        const selected = patch.threadId ? { userId: state.user.user_id, threadId: patch.threadId } : null;
        window.history.replaceState({ ...window.history.state, selectedConversation: selected }, '');
      } catch { /* History storage can be disabled. */ }
    }
    state = { ...state, ...patch };
    listeners.forEach((listener) => listener());
  }
  function setAdmin(patch) { set({ admin: { ...state.admin, ...patch } }); }
  function validAuth(version) { if (disposed || version !== authVersion) throw cancelled(); }
  function append(message) {
    const id = ++nextId;
    set({ messages: [...state.messages, { id, runId: state.runId, ...message }] });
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
    submittedTiming = null;
    progressTools.clear();
    activeUserMessageId = null;
  }
  function releaseAttachment(id) {
    const entry = uploadFiles.get(id);
    entry?.controller?.abort();
    if (entry?.previewUrl) URL.revokeObjectURL?.(entry.previewUrl);
    uploadFiles.delete(id);
  }
  function clearAttachments() {
    uploadRevision += 1;
    for (const id of uploadFiles.keys()) releaseAttachment(id);
    set({ attachments: [], attachmentError: '' });
  }
  function updateAttachment(id, patch) {
    if (uploadFiles.has(id)) set({ attachments: state.attachments.map((item) => item.id === id ? { ...item, ...patch } : item) });
  }
  async function uploadAttachment(id) {
    const entry = uploadFiles.get(id);
    if (!entry || !state.user || state.loggingOut || disposed) return;
    const revision = uploadRevision;
    entry.controller?.abort();
    entry.controller = new AbortController();
    updateAttachment(id, { status: 'uploading', error: '', content: null });
    const body = new FormData(); body.append('file', entry.file);
    try {
      const data = await json('/_ui/v1/attachments', { method: 'POST', body, signal: entry.controller.signal });
      if (revision !== uploadRevision || !uploadFiles.has(id)) return;
      if (!['image', 'file'].includes(data.type) || !data.url || !data.source_file_id)
        throw new Error('上传响应缺少文件信息，请重试');
      const { expires_at, ...content } = data;
      updateAttachment(id, { status: 'ready', content, expiresAt: expires_at || null });
    } catch (error) {
      if (revision === uploadRevision && uploadFiles.has(id) && error.name !== 'AbortError')
        updateAttachment(id, { status: 'failed', error: errorMessage(error) });
    }
  }
  async function addFiles(files) {
    if (!state.user || state.loggingOut || state.busy || disposed) return;
    const added = [], errors = [];
    let slots = MAX_ATTACHMENTS - state.attachments.length;
    for (const file of Array.from(files || [])) {
      if (!slots) { errors.push('每条消息最多添加 8 个附件'); break; }
      const image = file.type.startsWith('image/') || /\.(png|jpe?g|webp|gif|bmp|svg|heic)$/i.test(file.name);
      if (image && !/\.(png|jpe?g|webp)$/i.test(file.name)) {
        errors.push(`${file.name}：图片仅支持 PNG、JPEG、WebP`); continue;
      }
      if (file.size > (image ? MAX_IMAGE_BYTES : MAX_FILE_BYTES)) {
        errors.push(`${file.name}：${image ? '图片最大 10 MiB' : '文件最大 50 MiB'}`); continue;
      }
      const id = ++nextId;
      const previewUrl = image && URL.createObjectURL ? URL.createObjectURL(file) : '';
      uploadFiles.set(id, { file, previewUrl, controller: null });
      added.push({ id, name: file.name, size: file.size, previewUrl, status: 'uploading', error: '', content: null });
      slots -= 1;
    }
    set({ attachments: [...state.attachments, ...added], attachmentError: errors.join('；') });
    await Promise.all(added.map((item) => uploadAttachment(item.id)));
  }
  function removeAttachment(id) {
    releaseAttachment(id);
    set({ attachments: state.attachments.filter((item) => item.id !== id), attachmentError: '' });
  }
  function resetConversation() {
    stopRun();
    clearAttachments();
    fileRevision += 1;
    previewRevision += 1;
    summaryRevision += 1;
    set({ threadId: '', agentRole: DEFAULT_AGENT_ROLE, runId: '-', messages: [], ...emptyStudio(), threadLoading: false,
      prompt: '', imageUrl: '', busy: false, plan: emptyPlan(), status: 'idle', streamError: '', cancelError: '', cancelBusy: false,
      subtasks: [], subtaskError: '', workspaceFiles: emptyWorkspaceFiles(), filePreview: emptyFilePreview(), summaryHistory: emptySummaryHistory() });
  }
  function requireLogin(message = '') {
    authVersion += 1; threadVersion += 1; accountVersion += 1;
    resetConversation();
    set({ user: null, checking: false, loginBusy: false, loggingOut: false,
      loginError: message, status: 'signed_out', agentPrompt: '', skills: [], selectedSkills: [],
      skillsError: '', threads: [], threadsError: '', settingsOpen: false, imageOpen: false, admin: emptyAdmin(),
      subagentTypes: [], subagentsEnabled: false });
    set({ threadDeletion: emptyThreadDeletion() });
    set({ models: [], selectedModel: '', modelsLoading: false, modelsError: '',
      customModel: '', modelBaseUrl: '', modelApiKey: '', modelError: '',
      thinkingMode: 'default', thinkingFormat: 'enable_thinking' });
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
  async function loadModels() {
    if (!state.user || state.loggingOut || state.modelsLoading) return;
    const version = authVersion;
    set({ modelsLoading: true, modelsError: '' });
    try {
      const data = await json('/_ui/v1/models');
      if (!Array.isArray(data.models) || !data.models.length
        || data.models.some((model) => typeof model.id !== 'string' || !model.id)
        || !data.models.some((model) => model.id === data.default_model))
        throw new Error('模型列表为空或格式不正确');
      set({ models: data.models, selectedModel: state.selectedModel === CUSTOM_MODEL || data.models.some((model) => model.id === state.selectedModel)
        ? state.selectedModel : data.default_model });
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError')
        set({ modelsError: `模型列表加载失败：${errorMessage(error)}` });
    } finally {
      if (version === authVersion) set({ modelsLoading: false });
    }
  }
  async function loadSkills() {
    const version = authVersion;
    try {
      const data = await json('/_ui/v1/skills');
      const skills = data.skills || [];
      set({ skills, skillsError: '', selectedSkills: state.studio || state.threadId ? state.selectedSkills
        : skills.filter((skill) => skill.enabled_by_default).map((skill) => skill.id) });
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError') set({ skillsError: `技能列表加载失败：${errorMessage(error)}` });
    }
  }
  async function loadThreads() {
    if (!state.user || state.loggingOut) return;
    const version = authVersion, listVersion = ++threadVersion;
    try {
      const data = await json('/_ui/v1/threads/mine');
      if (listVersion === threadVersion) set({ threads: data.threads || [], threadsError: '' });
    } catch (error) {
      if (version === authVersion && listVersion === threadVersion && error.name !== 'AbortError')
        set({ threads: [], threadsError: '对话历史加载失败' });
    }
  }
  function requestThreadDeletion(thread) {
    if (!state.user || state.loggingOut || state.threadDeletion.deleting
      || !state.threads.some((item) => item.thread_id === thread.thread_id)
      || (state.busy && state.threadId === thread.thread_id)) return;
    set({ settingsOpen: false, threadDeletion: { threadId: thread.thread_id,
      title: isDramaThread(thread) ? projectTitle(thread.title) : thread.title || '新的 Agent 对话', deleting: false, error: '' } });
  }
  function closeThreadDeletion() {
    if (!state.threadDeletion.deleting) set({ threadDeletion: emptyThreadDeletion() });
  }
  async function deleteThread() {
    const target = state.threadDeletion.threadId;
    if (!state.user || state.loggingOut || !target || state.threadDeletion.deleting) return;
    const version = authVersion;
    set({ threadDeletion: { ...state.threadDeletion, deleting: true, error: '' } });
    try {
      try { await json(`/_ui/v1/threads/${encodeURIComponent(target)}`, { method: 'DELETE' }); }
      catch (error) { if (error.status !== 404) throw error; } // Already removed in another tab.
      validAuth(version);
      threadVersion += 1; // Discard list refreshes that began before deletion committed.
      if (state.threadId === target) { resetConversation(); set({ selectedSkills: [] }); }
      set({ threads: state.threads.filter((thread) => thread.thread_id !== target),
        threadsError: '', threadDeletion: emptyThreadDeletion() });
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError')
        set({ threadDeletion: { ...state.threadDeletion, deleting: false, error: errorMessage(error) } });
    }
  }
  async function loadSubagents() {
    try {
      const data = await json('/_ui/v1/subagents');
      set({ subagentTypes: data.agents || [], subagentsEnabled: data.enabled === true });
    } catch (error) {
      if (error.name !== 'AbortError') set({ subtaskError: `子 agent 配置加载失败：${errorMessage(error)}` });
    }
  }
  async function refreshSubtasks() {
    if (!state.user || !state.threadId || state.loggingOut) return;
    const threadId = state.threadId, view = viewVersion, revision = ++subtaskRevision;
    try {
      const data = await json(`/_ui/v1/threads/${encodeURIComponent(threadId)}/subtasks`);
      if (view === viewVersion && revision === subtaskRevision && threadId === state.threadId)
        set({ subtasks: data.tasks || [], subtaskError: '' });
    } catch (error) {
      if (view === viewVersion && revision === subtaskRevision && threadId === state.threadId && error.name !== 'AbortError')
        set({ subtaskError: `子任务加载失败：${errorMessage(error)}` });
    }
  }
  function setWorkspaceFilesOpen(open) {
    if (open === state.workspaceFiles.open) return;
    if (!open) { fileRevision += 1; summaryRevision += 1; closeWorkspaceFile(); }
    set({ workspaceFiles: { ...state.workspaceFiles, open, loading: false } });
    if (!open) set({ summaryHistory: { ...state.summaryHistory, loading: false } });
  }
  function closeWorkspaceFile() {
    previewRevision += 1;
    set({ filePreview: emptyFilePreview() });
  }
  async function openWorkspaceFile(path) {
    if (!state.user || !state.threadId || !state.workspaceFiles.open || state.loggingOut) return;
    const revision = ++previewRevision, threadId = state.threadId, version = authVersion;
    const current = () => revision === previewRevision && version === authVersion && threadId === state.threadId
      && state.workspaceFiles.open && !state.loggingOut;
    set({ filePreview: { path, name: path.split('/').pop(), loading: true, error: '', data: null } });
    try {
      const params = new URLSearchParams({ path });
      const data = await json(`/_ui/v1/threads/${encodeURIComponent(threadId)}/files/preview?${params}`);
      if (!current()) return;
      if (['docx', 'excel', 'office'].includes(data.kind)) {
        const result = await request(`/_ui/v1/threads/${encodeURIComponent(threadId)}/files/content?${params}`);
        if (!result.response.ok) await readJson(result);
        const buffer = await result.response.arrayBuffer();
        if (!current()) return;
        if (data.kind === 'office') {
          data.pdf = new Blob([buffer], { type: 'application/pdf' });
        } else if (data.kind === 'excel') {
          const { previewExcel } = await import('./excel.js');
          data.workbook = await previewExcel(buffer);
        } else {
          const { renderDocx } = await import('./docx.js');
          data.html = await renderDocx(buffer);
        }
      }
      if (current()) set({ filePreview: { ...state.filePreview, data, loading: false } });
    } catch (error) {
      if (current() && error.name !== 'AbortError')
        set({ filePreview: { ...state.filePreview, error: errorMessage(error), loading: false } });
    }
  }
  function setSummaryHistoryOpen(open) {
    if (!state.user || state.loggingOut) return;
    if (!open) summaryRevision += 1;
    set({ summaryHistory: { ...state.summaryHistory, open, loading: false } });
  }
  async function loadSummaryHistory(contextVersion = state.summaryHistory.contextVersion, append = false) {
    if (!state.user || !state.threadId || state.loggingOut) return;
    const threadId = state.threadId, version = authVersion, history = state.summaryHistory;
    const cursor = append && history.contextVersion === contextVersion ? history.nextCursor : null;
    if (append && !cursor) return;
    const revision = ++summaryRevision;
    const current = () => revision === summaryRevision && version === authVersion
      && threadId === state.threadId && !!state.user && !state.loggingOut;
    set({ summaryHistory: { ...history, contextVersion, loading: true, error: '',
      ...(contextVersion !== history.contextVersion ? { entries: [], loaded: false, nextCursor: null } : {}) } });
    try {
      const params = new URLSearchParams();
      if (contextVersion) params.set('context_version', contextVersion);
      if (cursor) params.set('cursor', cursor);
      const data = await json(`/_ui/v1/threads/${encodeURIComponent(threadId)}/summaries?${params}`);
      if (!current()) return;
      const entries = cursor ? [...new Map([...state.summaryHistory.entries, ...(data.summaries || [])]
        .map((entry) => [entry.checkpoint_id, entry])).values()] : data.summaries || [];
      set({ summaryHistory: { ...state.summaryHistory, entries, loaded: true,
        currentContextVersion: data.current_context_version || 1, nextCursor: data.next_cursor || null } });
    } catch (error) {
      if (current() && error.name !== 'AbortError')
        set({ summaryHistory: { ...state.summaryHistory, error: errorMessage(error),
          ...(error.status === 403 ? { entries: [], nextCursor: null, loaded: false } : {}) } });
    } finally {
      if (current()) set({ summaryHistory: { ...state.summaryHistory, loading: false } });
    }
  }
  async function loadWorkspaceFiles(path = state.workspaceFiles.path, append = false) {
    if (!state.user || !state.threadId || state.loggingOut) return;
    const threadId = state.threadId, version = authVersion;
    const files = state.workspaceFiles;
    const cursor = append && files.path === path ? files.nextCursor : null;
    if (append && !cursor) return;
    const revision = ++fileRevision;
    if (path !== files.path) closeWorkspaceFile();
    const current = () => revision === fileRevision && threadId === state.threadId && version === authVersion;
    set({ workspaceFiles: { ...files, path, loading: true, error: '',
      ...(path !== files.path ? { entries: [], loaded: false, nextCursor: null } : {}) } });
    try {
      const params = new URLSearchParams({ path });
      if (cursor) params.set('cursor', cursor);
      const data = await json(`/_ui/v1/threads/${encodeURIComponent(threadId)}/files?${params}`);
      if (!current()) return;
      const incoming = data.entries || [];
      const entries = cursor ? [...new Map([...state.workspaceFiles.entries, ...incoming]
        .map((entry) => [entry.path, entry])).values()] : incoming;
      entries.sort((a, b) => (a.kind !== 'directory') - (b.kind !== 'directory') || a.name.localeCompare(b.name));
      set({ workspaceFiles: { ...state.workspaceFiles, path: data.path || path, entries, loaded: true,
        enabled: data.enabled !== false, initialized: data.initialized === true, nextCursor: data.next_cursor || null } });
    } catch (error) {
      if (current() && error.name !== 'AbortError')
        set({ workspaceFiles: { ...state.workspaceFiles, error: errorMessage(error) } });
    } finally {
      if (current()) set({ workspaceFiles: { ...state.workspaceFiles, loading: false } });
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
  async function enterWorkspace(user, selected = null) {
    authVersion += 1;
    resetConversation();
    set({ user, checking: false, loginBusy: false, loginError: '', loggingOut: false, status: 'ready' });
    const view = viewVersion;
    await Promise.all([loadSkills(), loadModels(), loadThreads(), checkHealth(), loadSubagents()]);
    if (selected?.userId === user.user_id && viewVersion === view && !disposed
        && !state.busy && !state.prompt && !state.attachments.length) {
      const thread = state.threads.find((item) => item.thread_id === selected.threadId);
      if (thread) void openThread(thread);
    }
  }
  async function start() {
    const version = authVersion;
    try {
      const user = await json('/_ui/v1/auth/me');
      await enterWorkspace(user, globalThis.history?.state?.selectedConversation);
    } catch (error) {
      if (version === authVersion && error.name !== 'AbortError') requireLogin('暂时无法检查登录状态，请重新登录或稍后重试。');
    }
  }
  async function login(username, password) {
    if (state.loginBusy || state.checking) return;
    const version = authVersion;
    set({ loginBusy: true, loginError: '' });
    try {
      const data = await json('/_ui/v1/auth/login', post({ username: username.trim(), password }), { allow401: true });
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
    try { await json('/_ui/v1/auth/logout', { method: 'POST' }); requireLogin(); }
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
  function interruptUnfinishedTools() {
    set({ messages: state.messages.map((message) => message.role === 'tool' && message.status === 'running'
      ? { ...message, status: 'interrupted' } : message) });
  }
  function toolProgress(data, status) {
    const key = data.tool_call_id || data.tool_type || 'tool';
    if (status === 'running') progressTools.set(key, TOOL_PROGRESS[data.tool_type] || '正在执行工具…');
    else progressTools.delete(key);
    const labels = [...progressTools.values()];
    const taskCalls = labels.filter(label => label === TOOL_PROGRESS.task).length;
    const progress = [...new Set(labels)].map(label => label === TOOL_PROGRESS.task && taskCalls > 1
      ? `正在等待 ${taskCalls} 个子任务返回…` : label).join(' · ');
    set({ plan: { ...state.plan, label: progressTools.size ? progress
      : status === 'failed' ? '工具执行失败，正在处理…' : '工具已完成，正在继续处理…' } });
  }
  function applyRunMeta(data) {
    set({ runId: data.run_id || state.runId, threadId: data.thread_id || state.threadId });
    if (data.thread_id) void loadThreads();
  }
  async function reportBrowserTiming(runId, eventName) {
    const timing = submittedTiming;
    if (!timing || timing.runId !== runId || timing.reported.has(eventName)) return;
    timing.reported.add(eventName);
    const duration = Math.round(performance.now() - timing.started);
    // Reporting must not change the run state or interrupt message delivery.
    try {
      await fetchImpl(`/_ui/v1/runs/${encodeURIComponent(runId)}/timing`, {
        credentials: 'same-origin', keepalive: true,
        ...post({ event_name: eventName, duration_ms: duration }),
      });
    } catch { /* Run observation continues when telemetry delivery fails. */ }
  }
  function markFirstTextRendered(runId) {
    void reportBrowserTiming(runId, 'browser.first_text_rendered');
  }
  // Mutate only the local replay buffer or a fresh copy of live messages.
  function applyOperation(messages, runId, event, data, hidden, onProgress) {
    const index = messages.findIndex((m) => m.runId === runId && m.role === 'tool'
      && m.toolKey === (data.tool_call_id || data.tool_type || 'unknown_tool'));
    if (event === 'artifact.created') {
      messages.push({ id: ++nextId, runId, role: 'assistant', text: '', artifacts: [data.artifact] });
      if (data.artifact?.type === 'image' && messages[index]?.data.tool_type !== 'task') return true;
      return data.artifact?.type === 'file' ? false : hidden;
    }
    const status = { started: 'running', completed: 'completed', failed: 'failed' }[event.split('.').pop()];
    if (!status) return hidden;
    onProgress?.(data, status);
    if (data.tool_type === 'write_todos') return hidden;
    if (index >= 0) {
      const previous = messages[index];
      messages[index] = { ...previous, data: { ...previous.data, ...data }, status };
    } else {
      messages.push({ id: ++nextId, runId, role: 'tool', status, data,
        toolKey: data.tool_call_id || data.tool_type || 'unknown_tool' });
    }
    return status === 'running' && data.tool_type === 'publish_sandbox_files' ? false : hidden;
  }
  function failureMessage(data, runId) {
    return { role: 'error', text: data.error?.message || '任务执行失败，请稍后重试。', error: data.error, runId };
  }
  function handleEvent(event, data) {
    if (event === 'run.started') {
      progressTools.clear();
      const status = state.status === 'cancelling' ? 'cancelling' : 'running';
      set({ plan: { ...emptyPlan(), status }, status });
      applyRunMeta(data);
    } else if (event === 'run.cancelling') {
      set({ status: 'cancelling', plan: { ...state.plan, status: 'cancelling' }, cancelError: '' });
    } else if (['attachments.imported', 'attachments.parsing', 'attachments.parsed', 'attachments.parse_failed'].includes(event)) {
      const imported = data.attachments || [];
      const documentLabel = imported.length && imported.every((item) =>
        item.mime_type === 'application/pdf' || /\.pdf$/i.test(item.file_name || '')) ? 'PDF' : '文档';
      const documentStatusLabel = documentLabel === 'PDF' ? 'PDF ' : documentLabel;
      set({ messages: state.messages.map((message) => message.id === activeUserMessageId
        ? { ...message, artifacts: (message.artifacts || []).map((block) => imported.find((item) =>
          (block.source_file_id && item.source_file_id === block.source_file_id)
          || (block.attachment_id && item.attachment_id === block.attachment_id)
          || (!block.source_file_id && !block.attachment_id && item.file_name === block.file_name
            && item.size_bytes === block.size_bytes)) || block) } : message),
        plan: { ...state.plan, label: event === 'attachments.parsing' ? `正在解析${documentLabel === 'PDF' ? ' PDF' : '文档'}…`
          : event === 'attachments.parse_failed' ? `${documentStatusLabel}解析失败`
          : event === 'attachments.parsed' ? `${documentStatusLabel}已解析，正在处理…` : '附件已就绪，正在处理…' } });
    } else if (event === 'plan.updated') {
      if (data.thread_id && data.thread_id !== state.threadId) return;
      setPlan(data.todos, state.status === 'cancelling' ? 'cancelling' : 'running');
    } else if (event === 'message.delta') {
      if (!progressTools.size && data.text && state.plan.label !== '正在生成回复…')
        set({ plan: { ...state.plan, label: '正在生成回复…' } });
      appendDelta(data.text || '');
    } else if (event.startsWith('tool.call.') || event === 'artifact.created') {
      finishAssistant();
      const messages = [...state.messages];
      suppressText = applyOperation(messages, state.runId, event, data, suppressText, toolProgress);
      set({ messages });
      if (data.artifact?.metadata?.path?.startsWith('/workspace/')) {
        set({ workspaceFiles: { ...state.workspaceFiles, refreshVersion: state.workspaceFiles.refreshVersion + 1 } });
      }
    } else if (['run.completed', 'run.failed', 'run.cancelled'].includes(event)) {
      finishAssistant();
      const status = event.slice(4);
      interruptUnfinishedTools();
      setPlan(data.todos || state.plan.todos, status);
      applyRunMeta(data);
      set({ status, cancelError: '', cancelBusy: false });
      if (status === 'failed') append(failureMessage(data, data.run_id || state.runId));
    }
  }
  function parseEvent(raw, subscription) {
    const lines = raw.split('\n');
    const id = Number(lines.find((line) => line.startsWith('id:'))?.slice(3).trim());
    if (id && id <= subscription.cursor) return;
    const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim();
    const data = lines.filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart()).join('\n');
    if (event && data) {
      const payload = JSON.parse(data);
      if (['completed', 'failed', 'cancelled'].some(status => event === `run.${status}`
        || (event === 'run.snapshot' && payload.status === status))) {
        void reportBrowserTiming(subscription.runId, 'browser.terminal_received');
      }
      if (event === 'run.snapshot') {
        subscription.snapshot = true;
        handleEvent(`run.${payload.status}`, payload);
      } else handleEvent(event, payload);
      if (id) subscription.cursor = id;
      subscription.failures = 0;
      if (state.streamError) set({ streamError: '' });
    }
  }
  async function runStream(subscription, view) {
    let result;
    try { result = await request(`/_ui/v1/runs/${encodeURIComponent(subscription.runId)}/events?after=${subscription.cursor}`,
      { signal: subscription.signal }); }
    catch (error) {
      if (error.name === 'TypeError') throw new Error('无法连接服务，请检查网络后重试。', { cause: error });
      throw error;
    }
    const { response, version } = result;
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
        let chunk;
        try { chunk = await reader.read(); }
        catch (error) {
          validAuth(version);
          if (view !== viewVersion || error.name === 'AbortError') throw cancelled();
          // A terminal event is authoritative even if the connection then fails.
          if (['completed', 'failed', 'cancelled'].includes(state.status)) break;
          throw new Error(STREAM_INTERRUPTED, { cause: error });
        }
        const { done, value } = chunk;
        validAuth(version);
        if (view !== viewVersion) throw cancelled();
        buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n');
        let boundary;
        while ((boundary = buffer.indexOf('\n\n')) !== -1) {
          const raw = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
          parseEvent(raw, subscription);
        }
        if (done) break;
      }
      if (buffer.trim()) parseEvent(buffer, subscription);
      if (['running', 'cancelling'].includes(state.status)) throw new Error(STREAM_INTERRUPTED);
    } finally {
      try { await reader.cancel(); } catch { /* The request may already be aborted. */ }
      reader.releaseLock();
    }
  }
  async function observeRun(runId, view, signal, cursor = 0) {
    const subscription = { runId, cursor, failures: 0, signal, snapshot: false };
    while (view === viewVersion && !signal.aborted) {
      try {
        await runStream(subscription, view);
        if (subscription.snapshot) {
          // Restores saved artifacts and full text after a restart or terminal
          // snapshot, without appending a second copy of partially seen output.
          const data = await json(`/_ui/v1/threads/${encodeURIComponent(state.threadId)}/messages?page=1&page_size=100`);
          if (view !== viewVersion) return;
          const messages = historyMessages(data);
          if (!messages.some((m) => m.role === 'error' && m.runId === runId)) {
            messages.push(...state.messages.filter((m) => m.role === 'error' && m.runId === runId));
          }
          set({ messages });
        }
        return;
      } catch (error) {
        if (view !== viewVersion || signal.aborted || error.name === 'AbortError') return;
        flushAssistant();
        subscription.failures += 1;
        set({ streamError: subscription.failures > 3
          ? '暂时无法连接进度，请重新连接查看任务状态。关闭页面不会停止后台任务。' : STREAM_INTERRUPTED });
        if (subscription.failures > 3) return;
        await new Promise((resolve) => {
          const finish = () => { clearTimeout(timer); signal.removeEventListener('abort', finish); resolve(); };
          const timer = setTimeout(finish, reconnectDelay * 2 ** (subscription.failures - 1));
          signal.addEventListener('abort', finish, { once: true });
        });
      }
    }
  }
  function finishObservation(view) {
    if (view !== viewVersion) return;
    finishAssistant(); controller = null;
    set({ busy: ['running', 'cancelling'].includes(state.status), workspaceFiles: { ...state.workspaceFiles,
      refreshVersion: state.workspaceFiles.refreshVersion + 1 },
      summaryHistory: { ...state.summaryHistory, refreshVersion: state.summaryHistory.refreshVersion + 1 } });
  }
  async function cancelRun() {
    if (!state.user || state.loggingOut || !state.busy || state.cancelBusy || state.status === 'cancelling'
      || !state.runId || state.runId === '-') return;
    const view = viewVersion, runId = state.runId;
    set({ cancelBusy: true, cancelError: '', status: 'cancelling', plan: { ...state.plan, status: 'cancelling' } });
    try {
      const result = await json(`/_ui/v1/runs/${encodeURIComponent(runId)}/cancel`, post({}));
      if (view !== viewVersion || runId !== state.runId) return;
      if (result.status === 'cancelling' && ['running', 'cancelling'].includes(state.status))
        set({ status: 'cancelling', plan: { ...state.plan, status: 'cancelling' } });
      // Keep observing until the owner confirms cleanup. If the progress
      // connection already exhausted its retries, reconnect to get that proof.
      if (!controller && ['running', 'cancelling'].includes(state.status)) {
        controller = new AbortController();
        try { await observeRun(runId, view, controller.signal); }
        finally { finishObservation(view); }
      }
    } catch (error) {
      if (view === viewVersion && error.name !== 'AbortError' && ['running', 'cancelling'].includes(state.status))
        set({ status: 'running', plan: { ...state.plan, status: 'running' },
          cancelError: `停止请求未确认：${errorMessage(error)}。可以重试停止。` });
    } finally {
      if (view === viewVersion) set({ cancelBusy: false });
    }
  }
  async function send(drama) {
    if (!state.user || state.busy || state.loggingOut || state.threadLoading) return;
    if (state.studio === 'create' && (!drama || !state.skills.some(skill => skill.id === DRAMA_SKILL))) return;
    const brief = state.prompt.trim(), imageUrl = state.imageUrl.trim();
    if (!brief && !imageUrl && !state.attachments.length) return;
    const text = drama ? dramaPrompt(brief, drama) : brief;
    if (state.attachments.some((item) => item.status !== 'ready')) {
      set({ attachmentError: '请等待附件上传完成，或重试、移除上传失败的附件。' }); return;
    }
    if (state.attachments.length + Number(!!imageUrl) > MAX_ATTACHMENTS) {
      set({ attachmentError: '每条消息最多添加 8 个附件（含图片链接）。' }); return;
    }
    const expired = state.attachments.filter((item) => item.expiresAt && Date.parse(item.expiresAt) <= Date.now() + 30000);
    if (expired.length) {
      for (const item of expired) updateAttachment(item.id, { status: 'failed', error: '上传链接已过期，请重试上传' });
      return;
    }
    if (!state.threadId.trim() && !state.agentRole && !state.agentPrompt.trim()) {
      append({ role: 'error', text: '新会话使用 custom prompt 时，需要填写 Agent Prompt' }); return;
    }
    const body = { thread_id: state.threadId.trim() || null, stream: true, content: [] };
    if (state.selectedModel === CUSTOM_MODEL) {
      const model = state.customModel.trim(), base_url = state.modelBaseUrl.trim(), api_key = state.modelApiKey.trim();
      if (!model || !base_url || !api_key) {
        set({ modelError: '请填写模型 ID、API 基础地址和真实 API Key。' }); return;
      }
      let url;
      try { url = new URL(base_url); } catch { /* Report an actionable error below. */ }
      if (!url || !['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
        set({ modelError: '请填写有效的 HTTP(S) API 基础地址，不要包含 Key 或查询参数。' }); return;
      }
      Object.assign(body, { model, base_url, api_key });
    } else if (state.selectedModel) body.model = state.selectedModel;
    if (state.thinkingMode !== 'default') {
      body.enable_thinking = state.thinkingMode === 'enabled';
      if (state.thinkingFormat === 'chat_template_kwargs') body.thinking_parameter = 'chat_template_kwargs';
    }
    if (text) body.content.push({ type: 'text', text });
    if (imageUrl) body.content.push({ type: 'image', url: imageUrl, mime_type: 'image/png', file_name: imageUrl.split('/').pop() || 'image.png' });
    const attachments = state.attachments.map((item) => item.content);
    body.content.push(...attachments);
    if (!body.thread_id) {
      body.agent_role = state.agentRole || null;
      if (!body.agent_role) body.agent_prompt = state.agentPrompt.trim();
      body.active_skill_ids = [...state.selectedSkills];
    }
    const view = ++viewVersion;
    submittedTiming = null;
    set({ runId: '-', streamError: '', modelError: '', cancelError: '', cancelBusy: false });
    finishAssistant(); suppressText = false; progressTools.clear();
    activeUserMessageId = append({ role: 'user', text: [text, imageUrl && `[image] ${imageUrl}`].filter(Boolean).join('\n'),
      artifacts: attachments });
    if (!drama) clearAttachments();
    set({ busy: true, status: 'running', prompt: drama ? brief : '', imageUrl: '', plan: { ...emptyPlan(), status: 'running' } });
    controller = new AbortController();
    try {
      let result;
      const started = performance.now();
      try { result = await request('/_ui/v1/runs', { ...post(body), signal: controller.signal }); }
      catch (error) {
        if (error.name === 'TypeError') throw new Error('无法连接服务，请重新打开对话确认任务是否已提交。', { cause: error });
        throw error;
      }
      const accepted = await readJson(result);
      if (view !== viewVersion) return;
      submittedTiming = { runId: accepted.run_id, started, reported: new Set() };
      if (drama) {
        clearAttachments();
        set({ studio: 'board', prompt: '' });
      }
      applyRunMeta(accepted);
      set({ messages: state.messages.map((message) => message.id === activeUserMessageId
        ? { ...message, runId: accepted.run_id } : message) });
      await observeRun(accepted.run_id, view, controller.signal);
    }
    catch (error) {
      if (view === viewVersion && error.name !== 'AbortError') {
        finishAssistant(); interruptUnfinishedTools(); setPlan(state.plan.todos, 'failed');
        append({ role: 'error', text: errorMessage(error) }); set({ status: 'failed' });
      }
    } finally {
      finishObservation(view);
    }
  }
  function structuredMessage(role, blocks) {
    const hideText = role === 'assistant' && blocks.some((block) => block.type === 'image')
      && !blocks.some((block) => block.type === 'file');
    return { id: ++nextId, role, text: hideText ? '' : blocks.filter((block) => block.type === 'text').map((block) => block.text).join('\n'),
      artifacts: blocks.filter((block) => ['image', 'file'].includes(block.type)) };
  }
  function historyMessages(data, activeRunId = null) {
    return [...(data.messages || [])].reverse().flatMap((conversation) => {
      const messages = [], tools = new Map(), runId = conversation.run_id;
      if (conversation.user?.content?.length)
        messages.push({ ...structuredMessage('user', conversation.user.content), runId });
      // Active runs use the saved event prefix followed by live SSE.
      if (runId === activeRunId) return messages;
      if (conversation.events?.length) {
        let hidden = false, text = '';
        const flush = () => {
          if (text) messages.push({ id: ++nextId, runId, role: 'assistant', text });
          text = '';
        };
        for (const { event, data } of conversation.events) {
          if (event === 'message.delta') {
            if (!hidden) text += data.text || '';
            continue;
          }
          flush();
          if (event === 'run.failed') messages.push({ id: ++nextId, ...failureMessage(data, runId) });
          else hidden = applyOperation(messages, runId, event, data, hidden);
        }
        flush();
        for (const message of messages) {
          if (message.status === 'running') message.status = 'interrupted';
        }
        return messages;
      }
      for (const trace of conversation.tool_messages || []) {
        for (const record of trace.content || []) {
          if (!['tool_call', 'tool_callback'].includes(trace.role) || record.tool_name === 'write_todos') continue;
          const key = record.tool_call_id || record.tool_name || 'unknown_tool';
          let message = tools.get(key);
          if (!message) {
            message = { id: ++nextId, role: 'tool', toolKey: key, runId, status: 'interrupted',
              data: { run_id: runId, tool_call_id: record.tool_call_id, tool_type: record.tool_name } };
            tools.set(key, message); messages.push(message);
          }
          if (trace.role === 'tool_call') message.data.arguments = record.arguments || {};
          else {
            const payload = record.status === 'error' ? record.error || record.result : record.result;
            const result = payload && ['json', 'text'].includes(payload.type) && 'content' in payload ? payload.content : payload;
            message.status = record.status === 'error' ? 'failed' : 'completed';
            if (message.status === 'failed') message.data.error = { message: typeof result === 'string' ? result : '工具调用失败' };
            else message.data.result = result;
          }
        }
      }
      if (conversation.assistant?.content?.length)
        messages.push({ ...structuredMessage('assistant', conversation.assistant.content), runId });
      return messages;
    });
  }
  async function openThread(thread) {
    if (!state.user || state.loggingOut) return;
    stopRun(); const view = viewVersion;
    clearAttachments();
    fileRevision += 1;
    previewRevision += 1;
    summaryRevision += 1;
    const drama = isDramaThread(thread);
    set({ threadId: thread.thread_id, agentRole: thread.agent_role || '', busy: false, threadLoading: true,
      ...emptyStudio(), studio: drama ? 'board' : '', selectedSkills: thread.active_skill_ids || (drama ? [DRAMA_SKILL] : []),
      runId: '-', messages: [], plan: emptyPlan(), prompt: '', imageUrl: '', status: 'idle', streamError: '', cancelError: '', cancelBusy: false,
      subtasks: [], subtaskError: '', workspaceFiles: emptyWorkspaceFiles(state.workspaceFiles.open), filePreview: emptyFilePreview(),
      summaryHistory: emptySummaryHistory(state.summaryHistory.open) });
    try {
      const data = await json(`/_ui/v1/threads/${encodeURIComponent(thread.thread_id)}/messages?page=1&page_size=100`);
      if (view !== viewVersion) return;
      const messages = historyMessages(data, data.active_run_id);
      set({ messages, threadLoading: false, status: data.run_status || 'idle', busy: !!data.active_run_id,
        runId: data.active_run_id || '-' });
      setPlan(data.todos || [], data.run_status || '');
      if (data.active_run_id) {
        activeUserMessageId = messages.find((message) => message.role === 'user' && message.runId === data.active_run_id)?.id;
        let cursor = 0;
        for (const { sequence, event, data: payload } of data.active_run_events || []) {
          if (!Number.isSafeInteger(sequence) || sequence !== cursor + 1) break;
          handleEvent(event, payload);
          cursor = sequence;
        }
        flushAssistant();
        controller = new AbortController();
        try { await observeRun(data.active_run_id, view, controller.signal, cursor); }
        finally { finishObservation(view); }
      }
    } catch (error) {
      if (view === viewVersion && error.name !== 'AbortError') {
        set({ threadLoading: false });
        append({ role: 'error', text: `历史消息加载失败：${errorMessage(error)}` });
      }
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
      const data = await json(`/_ui/v1/admin/users?${params}`);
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
      const account = await json(userId ? `/_ui/v1/admin/users/${encodeURIComponent(userId)}` : '/_ui/v1/admin/users', post(values, userId ? 'PATCH' : 'POST'));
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
    start, login, logout, send, cancelRun, openThread, loadThreads, loadModels, loadAccounts, saveAccount,
    markFirstTextRendered,
    requestThreadDeletion, closeThreadDeletion, deleteThread,
    addFiles, removeAttachment, retryAttachment: uploadAttachment,
    loadSkills,
    readProduction(folder, signal) {
      if (!state.user || !state.threadId || state.loggingOut) throw cancelled();
      return readProduction(json, state.threadId, folder, signal);
    },
    newDrama() {
      if (!state.user || state.loggingOut || state.studio === 'create') return;
      resetConversation();
      set({ studio: 'create', agentRole: 'director', selectedSkills: [DRAMA_SKILL], settingsOpen: false });
    },
    toggleStudio(draft = '') {
      if (!state.threadId || !state.studio || state.studio === 'create') return;
      set({ studio: state.studio === 'board' ? 'chat' : 'board',
        ...(draft ? { prompt: [draft, state.prompt].filter(Boolean).join('\n') } : {}) });
    },
    refreshSubtasks, loadWorkspaceFiles, setWorkspaceFilesOpen, openWorkspaceFile, closeWorkspaceFile, loadSummaryHistory, setSummaryHistoryOpen,
    newThread() { if (state.user && !state.loggingOut) { resetConversation(); set({ selectedSkills: [] }); } },
    configure(patch) {
      const allowed = ['prompt', 'imageUrl', 'imageOpen', 'settingsOpen'];
      if (state.studio === 'board') allowed.push('studioFolder', 'studioShot');
      if (state.user && !state.loggingOut && !state.busy) allowed.push('threadId', 'agentRole', 'agentPrompt', 'selectedSkills', 'selectedModel', 'customModel', 'modelBaseUrl', 'modelApiKey', 'thinkingMode', 'thinkingFormat');
      const values = Object.fromEntries(Object.entries(patch).filter(([key]) => allowed.includes(key)));
      if (state.studio) {
        for (const key of ['threadId', 'agentRole', 'agentPrompt', 'selectedSkills']) delete values[key];
      }
      if ('selectedModel' in values && values.selectedModel !== CUSTOM_MODEL && !state.models.some((model) => model.id === values.selectedModel))
        delete values.selectedModel;
      for (const key of ['customModel', 'modelBaseUrl', 'modelApiKey'])
        if (key in values && typeof values[key] !== 'string') delete values[key];
      const thinkingValues = { thinkingMode: ['default', 'enabled', 'disabled'],
        thinkingFormat: ['enable_thinking', 'chat_template_kwargs'] };
      for (const [key, valid] of Object.entries(thinkingValues))
        if (key in values && !valid.includes(values[key])) delete values[key];
      if (['selectedModel', 'customModel', 'modelBaseUrl', 'modelApiKey'].some((key) => key in values))
        values.modelError = '';
      if ('threadId' in values && values.threadId !== state.threadId) {
        clearAttachments();
        fileRevision += 1;
        previewRevision += 1;
        summaryRevision += 1;
        values.workspaceFiles = emptyWorkspaceFiles(state.workspaceFiles.open);
        values.filePreview = emptyFilePreview();
        values.summaryHistory = emptySummaryHistory(state.summaryHistory.open);
      }
      set(values);
    },
    openAdmin() {
      if (!state.user?.is_admin || state.loggingOut) return;
      set({ settingsOpen: false, admin: { ...emptyAdmin(), open: true } });
      void loadAccounts(0, '');
    },
    closeAdmin() { if (!state.admin.saving) { accountVersion += 1; set({ admin: emptyAdmin() }); } },
    dispose() { authVersion += 1; stopRun(); clearAttachments(); disposed = true; listeners.clear(); },
  };
}
