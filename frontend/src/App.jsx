import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createWorkspace, STATUS_LABELS } from './workspace.js';
import Login from './components/Login.jsx';
import AdminPanel from './components/AdminPanel.jsx';
import Settings, { RoleOptions } from './components/Settings.jsx';
import ExecutionWorkspace from './components/ExecutionWorkspace.jsx';
import WorkspaceFiles from './components/WorkspaceFiles.jsx';
import useSidebarResize from './useExecutionResize.js';

function Composer({ state, workspace, promptRef }) {
  const dragDepth = useRef(0);
  const [dragging, setDragging] = useState(false);
  const [dropError, setDropError] = useState('');
  const locked = !state.user || state.loggingOut;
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
    }} onSubmit={(event) => { event.preventDefault(); void workspace.send(); }}>
    <div className="composer-box">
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
      <textarea id="prompt" ref={promptRef} rows="1" placeholder="给 Agent 发送消息…"
      aria-label="消息内容" disabled={locked} value={state.prompt} onChange={(event) => workspace.configure({ prompt: event.target.value })}
      onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
        event.preventDefault(); event.currentTarget.form.requestSubmit();
      } }} />
      <div className="composer-tools composer-tools-minimal"><div className="composer-tools-right"><span className="shortcut-hint">⌘ ↵ 发送</span>
        <button id="send" type="submit" aria-label="发送消息" disabled={locked || state.busy || waiting}>↑</button></div></div>
    </div>
    {(dropError || state.attachmentError) && <p className="composer-attachment-error" role="alert">{dropError || state.attachmentError}</p>}
    {state.streamError && <p className="composer-attachment-error" role="status">{state.streamError} <button type="button"
      onClick={() => void workspace.openThread({ thread_id: state.threadId, agent_role: state.agentRole })}>重新连接</button></p>}
    <p className="composer-hint">支持拖入文件或图片，也可粘贴截图。Agent 可能会出错，请核对重要信息。</p>
  </form>;
}

export default function App({ workspace: providedWorkspace }) {
  const [workspace] = useState(() => providedWorkspace || createWorkspace());
  const state = useSyncExternalStore(workspace.subscribe, workspace.getSnapshot);
  const filesOpen = !!state.user && state.workspaceFiles.open;
  const fileResize = useSidebarResize(filesOpen, () => workspace.setWorkspaceFilesOpen(true), {
    storageKey: 'deepagent.workspace-files-width', defaultWidth: 328, maximum: 960,
    overlayViewport: 1100, label: '工作区文件栏', controls: 'workspaceFileSidebar',
  });
  const prompt = useRef(null), settingsButton = useRef(null), adminButton = useRef(null);
  const locked = !state.user || state.admin.open;
  useEffect(() => { void workspace.start(); return () => workspace.dispose(); }, [workspace]);
  useEffect(() => { if (state.user) prompt.current?.focus(); }, [state.user?.user_id]);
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
  return <main className="shell">
    <aside className="app-sidebar" aria-label="工作区导航" inert={locked}>
      <header className="sidebar-brand"><div className="rancy-mark"><span>✦</span><i /><i /></div><div className="brand-copy"><strong>rancy_agent</strong></div></header>
      <button className="new-chat" type="button" disabled={!state.user || state.loggingOut} onClick={newThread}><span>＋</span> 新建对话 <kbd>⌘ K</kbd></button>
      <nav className="conversation-nav" aria-label="对话列表"><div className="nav-heading"><span>最近对话</span>
        <button type="button" aria-label="刷新对话" onClick={workspace.loadThreads} disabled={!state.user || state.loggingOut}>↻</button></div>
        {!state.user ? <div className="conversation">登录后查看对话历史</div> : state.threadsError ? <div className="conversation">{state.threadsError}</div>
          : !state.threads.length ? <div className="conversation">暂无对话历史</div> : state.threads.map((thread) => <button
            type="button" className={`conversation${thread.thread_id === state.threadId ? ' active' : ''}`} key={thread.thread_id}
            disabled={state.loggingOut} onClick={() => workspace.openThread(thread)}>
            <span className="conversation-dot teal" /><span>{thread.title || '新的 Agent 对话'}</span></button>)}
      </nav>
      <footer className="sidebar-footer"><div className="account-button account-summary"><span className="avatar">{state.user?.username.slice(0, 2).toUpperCase() || '?'}</span>
        <span><strong>{state.user?.username || '未登录'}</strong><small>{state.user
          ? `${state.user.username} · ${state.user.is_admin ? '管理员' : levels[state.user.access_level] || '用户'}` : '请先登录'}</small></span></div></footer>
    </aside>
    <div className={`chat-layout${filesOpen ? ' has-file-sidebar' : ''}${fileResize.resizing ? ' file-sidebar-resizing' : ''}`}
      ref={fileResize.stageRef} style={{ '--workspace-files-width': `${fileResize.width}px` }} inert={locked}>
    <section className="workspace" inert={locked}>
      <header className="topbar"><div className="agent-identity"><div className="agent-orb"><span>✦</span></div><div>
        <label className="topbar-agent-selector"><select aria-label="选择 Agent 角色" value={state.agentRole}
          disabled={!state.user || state.busy || state.loggingOut || !!state.threadId.trim()}
          onChange={(event) => workspace.configure({ agentRole: event.target.value })}><RoleOptions /></select></label>
        <span><i style={{ background: ['failed', 'offline'].includes(state.status) ? '#e16d68' : state.status === 'running' ? '#dfaa44' : '#55bd88' }} />
          <em role="status">{STATUS_LABELS[state.status] || state.status}</em></span></div></div>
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
          <button id="settingsTop" ref={settingsButton} className="top-settings" type="button" aria-expanded={state.settingsOpen}
            onClick={() => workspace.configure({ settingsOpen: true })}>配置 Agent <span aria-hidden="true">⚙</span></button>
        </div>
      </header>
      <ExecutionWorkspace key={state.threadId} state={state} workspace={workspace}>
        <Composer state={state} workspace={workspace} promptRef={prompt} />
      </ExecutionWorkspace>
    </section>
    {state.user && <div className="workspace-files-resize-handle" {...fileResize.separatorProps}><span aria-hidden="true" /></div>}
    <WorkspaceFiles state={state} workspace={workspace} />
    </div>
    <Settings state={state} workspace={workspace} />
    {state.admin.open && state.user?.is_admin && <AdminPanel state={state} workspace={workspace} />}
    {!state.user && <Login state={state} workspace={workspace} />}
  </main>;
}
