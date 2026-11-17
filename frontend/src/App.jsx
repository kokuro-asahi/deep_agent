import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createWorkspace, STATUS_LABELS } from './workspace.js';
import Login from './components/Login.jsx';
import AdminPanel from './components/AdminPanel.jsx';
import Settings, { RoleOptions } from './components/Settings.jsx';
import { Messages, TaskPlan } from './components/Messages.jsx';
import Subagents from './components/Subagents.jsx';

function Composer({ state, workspace, promptRef }) {
  const imageRef = useRef(null);
  const locked = !state.user || state.loggingOut;
  useLayoutEffect(() => {
    const prompt = promptRef.current;
    prompt.style.height = 'auto'; prompt.style.height = `${Math.min(prompt.scrollHeight, 160)}px`;
  }, [state.prompt, promptRef]);
  useEffect(() => { if (state.imageOpen) imageRef.current?.focus(); }, [state.imageOpen]);
  return <form id="composer" className="composer" onSubmit={(event) => { event.preventDefault(); void workspace.send(); }}>
    <div className="composer-box"><textarea id="prompt" ref={promptRef} rows="1" placeholder="给 Agent 发送消息…"
      aria-label="消息内容" disabled={locked} value={state.prompt} onChange={(event) => workspace.configure({ prompt: event.target.value })}
      onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
        event.preventDefault(); event.currentTarget.form.requestSubmit();
      } }} />
      <div className="composer-tools"><div className="composer-tools-left">
        <button className="tool-button" type="button" aria-label="添加附件" disabled title="暂不支持文件附件">＋</button>
        <button className="tool-button image-tool" type="button" aria-label="添加图片链接" aria-expanded={state.imageOpen}
          disabled={locked} onClick={() => workspace.configure({ imageOpen: !state.imageOpen })}>▧</button>
        <button className="mode-chip" type="button" disabled>深度思考 <span>⌄</span></button>
      </div><div className="composer-tools-right"><span className="shortcut-hint">⌘ ↵ 发送</span>
        <button id="send" type="submit" aria-label="发送消息" disabled={locked || state.busy}>↑</button></div></div>
    </div>
    <input className={`image-url${state.imageOpen ? ' show' : ''}`} ref={imageRef} placeholder="粘贴图片 URL 后发送" aria-label="图片 URL"
      autoComplete="off" value={state.imageUrl} disabled={locked} onChange={(event) => workspace.configure({ imageUrl: event.target.value })} />
    <p className="composer-hint">Agent 可能会出错，请核对重要信息。</p>
  </form>;
}

export default function App({ workspace: providedWorkspace }) {
  const [workspace] = useState(() => providedWorkspace || createWorkspace());
  const state = useSyncExternalStore(workspace.subscribe, workspace.getSnapshot);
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
          <button id="settingsTop" ref={settingsButton} className="top-settings" type="button" aria-expanded={state.settingsOpen}
            onClick={() => workspace.configure({ settingsOpen: true })}>配置 Agent <span aria-hidden="true">⚙</span></button>
        </div>
      </header>
      <div className="run-progress">
        <TaskPlan plan={state.plan} />
        <Subagents state={state} workspace={workspace} />
      </div>
      <Messages messages={state.messages} threadId={state.threadId} />
      <Composer state={state} workspace={workspace} promptRef={prompt} />
    </section>
    <Settings state={state} workspace={workspace} />
    {state.admin.open && state.user?.is_admin && <AdminPanel state={state} workspace={workspace} />}
    {!state.user && <Login state={state} workspace={workspace} />}
  </main>;
}
