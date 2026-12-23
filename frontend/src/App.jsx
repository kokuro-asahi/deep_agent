import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createWorkspace, CUSTOM_MODEL, STATUS_LABELS } from './workspace.js';
import Login from './components/Login.jsx';
import AdminPanel from './components/AdminPanel.jsx';
import Settings, { RoleOptions } from './components/Settings.jsx';
import ExecutionWorkspace from './components/ExecutionWorkspace.jsx';
import WorkspaceFiles from './components/WorkspaceFiles.jsx';
import DeleteThreadDialog from './components/DeleteThreadDialog.jsx';
import useSidebarResize from './useExecutionResize.js';
import { DramaHome, Storyboard, StudioIcon } from './components/DramaStudio.jsx';
import { isDramaThread, projectTitle } from './drama.js';

function Composer({ state, workspace, promptRef, drama, children, unavailable }) {
  const dragDepth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [dropError, setDropError] = useState('');
  const locked = !state.user || state.loggingOut || state.threadLoading || !!(drama && state.busy);
  const uploadLocked = locked || state.busy;
  const attachments = state.attachments || [];
  const waiting = attachments.some((item) => item.status !== 'ready');
  const isFileDrag = (event) => Array.from(event.dataTransfer?.types || []).includes('Files');
  function receiveFiles(files) { setDropError(''); void workspace.addFiles(files); }
  useLayoutEffect(() => {
    const prompt = promptRef.current;
    prompt.style.height = 'auto'; prompt.style.height = `${Math.min(prompt.scrollHeight, 160)}px`;
  }, [state.prompt, promptRef]);
  return <form id="composer" className={`composer${dragging ? ' dragging-files' : ''}`}
    onDragEnter={(event) => {
      if (!isFileDrag(event)) return;
      event.preventDefault(); dragDepth.current += 1; setDragging(true);
    }} onDragOver={(event) => {
      if (!isFileDrag(event)) return;
      event.preventDefault(); event.dataTransfer.dropEffect = uploadLocked ? 'none' : 'copy';
    }} onDragLeave={(event) => {
      if (!dragDepth.current) return;
      event.preventDefault(); dragDepth.current -= 1;
      if (!dragDepth.current) setDragging(false);
    }} onDrop={(event) => {
      if (!isFileDrag(event) && !event.dataTransfer?.files?.length) return;
      event.preventDefault(); dragDepth.current = 0; setDragging(false);
      if (uploadLocked) return;
      const directories = Array.from(event.dataTransfer.items || []).some((item) => item.webkitGetAsEntry?.()?.isDirectory);
      if (directories) { setDropError('请拖入文件，暂不支持整个文件夹。'); return; }
      receiveFiles(event.dataTransfer.files);
    }} onPaste={(event) => {
      if (!event.clipboardData.files?.length) return;
      event.preventDefault(); if (!uploadLocked) receiveFiles(event.clipboardData.files);
    }} onSubmit={(event) => { event.preventDefault(); if (!unavailable) void workspace.send(drama); }}>
    <div className="composer-box">
      {children}
      {dragging && <div className="composer-drop-hint" role="status">
        <span aria-hidden="true">＋</span>{uploadLocked ? '当前暂不可添加附件' : '松开即可添加文件或图片'}</div>}
      {!!attachments.length && <ul className="composer-attachments" aria-label="待发送附件">{attachments.map((item) =>
        <li className={`composer-attachment ${item.status}`} key={item.id}>
          {item.previewUrl ? <img src={item.previewUrl} alt="" /> : <span className="composer-file-icon" aria-hidden="true">↥</span>}
          <div className="composer-attachment-copy"><strong title={item.name}>{item.name}</strong>
            <small role="status">{item.status === 'uploading' ? '正在上传…' : item.status === 'failed' ? item.error
              : `${item.size < 1024 * 1024 ? `${Math.max(1, Math.ceil(item.size / 1024))} KB` : `${(item.size / (1024 * 1024)).toFixed(1)} MB`} · 已上传`}</small></div>
          {item.status === 'failed' && <button className="attachment-retry" type="button" aria-label={`重试上传 ${item.name}`}
            onClick={() => void workspace.retryAttachment(item.id)}>重试</button>}
          <button className="attachment-remove" type="button" aria-label={`移除附件 ${item.name}`}
            onClick={() => workspace.removeAttachment(item.id)}>×</button>
        </li>)}</ul>}
      <textarea id="prompt" ref={promptRef} rows={drama ? 4 : 1} placeholder={drama ? '写下故事创意、粘贴剧本，或上传已有文稿…' : '给 Agent 发送消息…'}
      aria-label="消息内容" disabled={locked} value={state.prompt} onChange={(event) => workspace.configure({ prompt: event.target.value })}
      onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
        event.preventDefault(); event.currentTarget.form.requestSubmit();
      } }} />
      <div className="composer-tools composer-tools-minimal">
        <label className="studio-upload"><StudioIcon name="attach" />{drama ? '上传素材' : '附件'}
          <input type="file" multiple disabled={uploadLocked} aria-label="上传素材" onChange={event => {
            receiveFiles(event.target.files); event.target.value = '';
          }} /></label>
        <div className="composer-tools-right">{!drama && <span className="shortcut-hint">Ctrl / ⌘ ↵ 发送</span>}
        <label className={`composer-thinking${state.thinkingMode === 'enabled' ? ' active' : ''}`}>
          <span>思考</span><select aria-label="思考模式" value={state.thinkingMode} disabled={locked || state.busy}
            onChange={(event) => workspace.configure({ thinkingMode: event.target.value })}>
            <option value="default">默认</option><option value="enabled">开启</option><option value="disabled">关闭</option>
          </select>
        </label>
        <label className="composer-model" title={state.selectedModel === CUSTOM_MODEL ? state.customModel || '自定义模型' : state.selectedModel || '使用服务器默认模型'}>
          <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><rect x="4" y="4" width="12" height="12" rx="3" />
            <path d="M7 1.5v2M13 1.5v2M7 16.5v2M13 16.5v2M1.5 7h2M1.5 13h2M16.5 7h2M16.5 13h2M8 8h4v4H8z" /></svg>
          <select aria-label="选择模型" value={state.selectedModel}
            disabled={locked || state.busy || state.modelsLoading}
            onChange={(event) => workspace.configure({ selectedModel: event.target.value })}>
            {!state.models.length && <option value="">{state.modelsLoading ? '正在加载模型…' : '默认模型'}</option>}
            {state.models.map((model) => <option key={model.id} value={model.id}>{model.name || model.id}</option>)}
            <option value={CUSTOM_MODEL}>自定义模型…</option>
          </select>
          <svg className="model-chevron" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg>
        </label>
        {drama ? <button className="studio-primary" type="submit"
          disabled={locked || waiting || unavailable || (!state.prompt.trim() && !attachments.length)}>
          {state.busy ? '正在创建…' : '开始制作'} <StudioIcon name="arrow" /></button>
          : state.busy ? <button id="stop" type="button" aria-label={state.status === 'cancelling' ? '正在停止' : '停止本轮任务'}
          className="stop-run" disabled={locked || state.cancelBusy || state.status === 'cancelling' || state.runId === '-'}
          onClick={() => { void workspace.cancelRun(); }} title="停止本轮任务及其子 Agent">■</button>
          : <button id="send" type="submit" aria-label="发送消息" disabled={locked || waiting}>↑</button>}</div></div>
      {state.selectedModel === CUSTOM_MODEL && <fieldset className="composer-model-fields" disabled={locked || state.busy}>
        <legend>本轮模型配置</legend>
        <label>模型 ID<input aria-label="模型 ID" placeholder="qwen3.7-plus" maxLength={256}
          value={state.customModel} onChange={(event) => workspace.configure({ customModel: event.target.value })} /></label>
        <label>API 基础地址<input aria-label="API 基础地址" placeholder="https://…/v1" maxLength={2048}
          value={state.modelBaseUrl} onChange={(event) => workspace.configure({ modelBaseUrl: event.target.value })} /></label>
        <label>API Key<input aria-label="API Key" type="password" placeholder="填写真实 API Key" maxLength={16384}
          autoCapitalize="none" autoComplete="off" spellCheck={false}
          value={state.modelApiKey} onChange={(event) => workspace.configure({ modelApiKey: event.target.value })} /></label>
        <small>填写真实 Key，随本轮请求发送；仅在当前页面暂存，退出登录后清除。</small>
      </fieldset>}
      {state.thinkingMode !== 'default' && <fieldset className="composer-thinking-fields" disabled={locked || state.busy}>
        <legend>思考设置</legend>
        <label>参数格式<select aria-label="思考参数格式" value={state.thinkingFormat}
          onChange={(event) => workspace.configure({ thinkingFormat: event.target.value })}>
          <option value="enable_thinking">千问 / enable_thinking</option>
          <option value="chat_template_kwargs">本地 vLLM / chat_template_kwargs</option>
        </select></label>
        <small>请按模型服务选择参数格式。部分模型不支持关闭思考；选择“默认”时不发送思考参数。</small>
      </fieldset>}
    </div>
    {state.modelError && <p className="composer-model-error" role="alert">{state.modelError}</p>}
    {state.cancelError && <p className="composer-model-error" role="alert">{state.cancelError}</p>}
    {(dropError || state.attachmentError) && <p className="composer-attachment-error" role="alert">{dropError || state.attachmentError}</p>}
    {state.modelsError && <p className="composer-model-error" role="status">{state.modelsError}，仍可继续发送消息。
      <button type="button" disabled={locked || state.modelsLoading || state.busy} onClick={() => void workspace.loadModels()}>重新加载</button></p>}
    {state.streamError && <p className="composer-attachment-error" role="status">{state.streamError} <button type="button"
      onClick={() => void workspace.openThread({ thread_id: state.threadId, agent_role: state.agentRole, active_skill_ids: state.selectedSkills })}>重新连接</button></p>}
    {!drama && <p className="composer-hint">支持拖入文件或图片，也可粘贴截图。Agent 可能会出错，请核对重要信息。</p>}
  </form>;
}

export default function App({ workspace: providedWorkspace }) {
  const [workspace] = useState(() => providedWorkspace || createWorkspace());
  const state = useSyncExternalStore(workspace.subscribe, workspace.getSnapshot);
  const [collapsed, setCollapsed] = useState(false);
  const creating = state.studio === 'create', board = state.studio === 'board';
  const filesOpen = !!state.user && state.workspaceFiles.open;
  const fileResize = useSidebarResize(filesOpen, () => workspace.setWorkspaceFilesOpen(true), {
    storageKey: 'deepagent.workspace-files-width', defaultWidth: 328, maximum: 960,
    overlayViewport: 1100, label: '工作区文件栏', controls: 'workspaceFileSidebar',
  });
  const prompt = useRef(null), settingsButton = useRef(null), adminButton = useRef(null);
  const locked = !state.user || state.admin.open || !!state.threadDeletion.threadId;
  useEffect(() => { void workspace.start(); return () => workspace.dispose(); }, [workspace]);
  useEffect(() => { if (state.user && !creating) prompt.current?.focus(); }, [state.user?.user_id, state.studio]);
  const wasAdminOpen = useRef(false);
  useEffect(() => {
    if (wasAdminOpen.current && !state.admin.open && state.user) adminButton.current?.focus();
    wasAdminOpen.current = state.admin.open;
  }, [state.admin.open, state.user]);
  useEffect(() => {
    const shortcut = (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && !locked) {
        event.preventDefault(); workspace.newThread(); prompt.current?.focus();
      }
      if (event.key === 'Escape' && state.settingsOpen) {
        workspace.configure({ settingsOpen: false }); settingsButton.current?.focus();
      }
    };
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, [workspace, locked, state.settingsOpen]);
  function newThread() { workspace.newThread(); prompt.current?.focus(); }
  const levels = { 1: '初级用户', 2: '中级用户', 3: '高级用户' };
  return <main className={`shell${collapsed ? ' nav-collapsed' : ''}`}>
    <aside className="app-sidebar" aria-label="工作区导航" inert={locked}>
      <header className="sidebar-brand"><div className="rancy-mark"><span>✦</span><i /><i /></div><div className="brand-copy"><strong>rancy_agent</strong></div></header>
      <button className="new-chat" type="button" disabled={!state.user || state.loggingOut} onClick={newThread}><span>＋</span> 新建对话 <kbd>Ctrl / ⌘ K</kbd></button>
      <button className="studio-entry" type="button" aria-current={creating ? 'page' : undefined}
        disabled={!state.user || state.loggingOut} onClick={workspace.newDrama}>
        <StudioIcon name="film" />短剧创作<StudioIcon name="arrow" /></button>
      <nav className="conversation-nav" aria-label="对话列表"><div className="nav-heading"><span>最近对话</span>
        <button type="button" aria-label="刷新对话" onClick={workspace.loadThreads} disabled={!state.user || state.loggingOut}>↻</button></div>
        {!state.user ? <div className="conversation">登录后查看对话历史</div> : state.threadsError ? <div className="conversation">{state.threadsError}</div>
          : !state.threads.length ? <div className="conversation">暂无对话历史</div> : state.threads.map((thread) => <div
            className={`conversation-row${thread.thread_id === state.threadId ? ' active' : ''}`} key={thread.thread_id}>
            <button type="button" className={`conversation${thread.thread_id === state.threadId ? ' active' : ''}`}
              disabled={state.loggingOut} onClick={() => workspace.openThread(thread)}>
              {isDramaThread(thread) ? <StudioIcon name="film" /> : <span className="conversation-dot teal" />}
              <span>{isDramaThread(thread) ? projectTitle(thread.title) : thread.title || '新的 Agent 对话'}</span></button>
            <button type="button" className="conversation-delete" aria-label={`删除对话：${isDramaThread(thread) ? projectTitle(thread.title) : thread.title || '新的 Agent 对话'}`}
              title={state.busy && thread.thread_id === state.threadId ? '对话正在执行，完成后可删除' : '删除对话'}
              disabled={state.loggingOut || (state.busy && thread.thread_id === state.threadId)}
              onClick={() => workspace.requestThreadDeletion(thread)}>
              <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M3.5 5.5h13M7.5 5.5v-2h5v2M5.5 5.5l.7 11h7.6l.7-11M8.5 8.5v5M11.5 8.5v5" /></svg>
            </button></div>)}
      </nav>
      <footer className="sidebar-footer"><div className="account-button account-summary"><span className="avatar">{state.user?.username.slice(0, 2).toUpperCase() || '?'}</span>
        <span><strong>{state.user?.username || '未登录'}</strong><small>{state.user
          ? `${state.user.username} · ${state.user.is_admin ? '管理员' : levels[state.user.access_level] || '用户'}` : '请先登录'}</small></span></div></footer>
    </aside>
    <div className={`chat-layout${filesOpen ? ' has-file-sidebar' : ''}${fileResize.resizing ? ' file-sidebar-resizing' : ''}`}
      ref={fileResize.stageRef} style={{ '--workspace-files-width': `${fileResize.width}px` }} inert={locked}>
    <section className="workspace" inert={locked}>
      <header className="topbar"><div className="agent-identity">
        <button className="nav-toggle" type="button" aria-label={collapsed ? '展开导航' : '收起导航'}
          aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)}><StudioIcon name="panel" /></button>
        {state.studio ? <div className="studio-heading"><strong>{creating ? '短剧创作' : board ? '分镜工作台' : '导演对话'}</strong>
          {!creating && <button type="button" onClick={() => workspace.toggleStudio()}>
            <StudioIcon name={board ? 'chat' : 'film'} />{board ? '导演对话' : '分镜工作台'}</button>}</div>
        : <><div className="agent-orb"><span>✦</span></div><div>
        <label className="topbar-agent-selector"><select aria-label="选择 Agent 角色" value={state.agentRole}
          disabled={!state.user || state.busy || state.loggingOut || !!state.threadId.trim()}
          onChange={(event) => workspace.configure({ agentRole: event.target.value })}><RoleOptions /></select></label>
        <span><i style={{ background: ['failed', 'offline'].includes(state.status) ? '#e16d68' : ['running', 'cancelling'].includes(state.status) ? '#dfaa44' : '#55bd88' }} />
          <em role="status">{STATUS_LABELS[state.status] || state.status}</em></span></div></>}</div>
        <div className="topbar-actions">{state.user?.is_admin && <button ref={adminButton} className="auth-logout admin-entry" type="button"
          disabled={state.loggingOut} onClick={workspace.openAdmin}>账户管理</button>}
          {state.user && <button className="auth-logout" type="button" disabled={state.loggingOut} onClick={workspace.logout}>退出登录</button>}
          <button className="round-button" type="button" aria-label="新建对话" disabled={!state.user || state.loggingOut} onClick={newThread}>＋</button>
          <button className={`workspace-files-toggle${state.workspaceFiles.open ? ' active' : ''}`} type="button"
            aria-label="工作区文件" aria-expanded={state.workspaceFiles.open} aria-controls="workspaceFileSidebar"
            disabled={!state.user || state.loggingOut}
            onClick={() => workspace.setWorkspaceFilesOpen(!state.workspaceFiles.open)}>
            <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><rect x="2.5" y="3.5" width="15" height="13" rx="2" />
              <path d="M12.5 3.5v13M15 7h.5M15 10h.5" /></svg><span>工作区</span>
          </button>
          {!state.studio && <button id="settingsTop" ref={settingsButton} className="top-settings" type="button" aria-expanded={state.settingsOpen}
            onClick={() => workspace.configure({ settingsOpen: true })}>配置 Agent <span aria-hidden="true">⚙</span></button>}
        </div>
      </header>
      {creating ? <DramaHome state={state} workspace={workspace} Composer={Composer} promptRef={prompt} />
      : board ? <Storyboard key={state.threadId} state={state} workspace={workspace} />
      : <ExecutionWorkspace key={state.threadId} state={state} workspace={workspace}>
        <Composer state={state} workspace={workspace} promptRef={prompt} />
      </ExecutionWorkspace>}
    </section>
    {state.user && <div className="workspace-files-resize-handle" {...fileResize.separatorProps}><span aria-hidden="true" /></div>}
    <WorkspaceFiles state={state} workspace={workspace} />
    </div>
    <Settings state={state} workspace={workspace} />
    {state.admin.open && state.user?.is_admin && <AdminPanel state={state} workspace={workspace} />}
    {state.user && state.threadDeletion.threadId && <DeleteThreadDialog state={state} workspace={workspace} />}
    {!state.user && <Login state={state} workspace={workspace} />}
  </main>;
}
