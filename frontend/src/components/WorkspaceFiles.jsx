import React, { useEffect, useRef } from 'react';
import SummaryHistory from './SummaryHistory.jsx';
import WorkspaceFilePreview from './WorkspaceFilePreview.jsx';

function fileSize(value) {
  if (!Number.isFinite(value)) return '—';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function modifiedAt(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? date.toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }) : '—';
}

function FileSymbol({ directory = false, name = '' }) {
  const extension = name.includes('.') ? name.split('.').pop().toLowerCase() : '';
  const tone = directory ? 'folder' : ['csv', 'xlsx', 'json'].includes(extension) ? 'green'
    : ['ppt', 'pptx'].includes(extension) ? 'amber' : extension === 'pdf' ? 'red'
      : ['py', 'js', 'ts'].includes(extension) ? 'purple' : 'blue';
  return <span className={`workspace-entry-icon ${tone}`} aria-hidden="true">
    <svg viewBox="0 0 24 24" fill="none">{directory
      ? <path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z" />
      : <><path d="M6 3h8l4 4v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z" />
        <path d="M13 3v5h5M8 12h6M8 16h6" /></>}</svg>
  </span>;
}

export default function WorkspaceFiles({ state, workspace }) {
  const files = state.workspaceFiles;
  const sidebar = useRef(null), closeButton = useRef(null);
  const previewPath = useRef('');
  const previousPreview = useRef('');
  previewPath.current = state.filePreview?.path || '';
  useEffect(() => {
    if (previousPreview.current && !previewPath.current && files.open) closeButton.current?.focus();
    previousPreview.current = previewPath.current;
  }, [state.filePreview?.path, files.open]);
  useEffect(() => {
    if (files.open && state.user && state.threadId && !state.loggingOut)
      void workspace.loadWorkspaceFiles();
  }, [workspace, files.open, state.threadId, state.user?.user_id, state.loggingOut, files.refreshVersion]);
  useEffect(() => {
    if (!files.open) return;
    const previous = document.activeElement;
    closeButton.current?.focus();
    const panel = sidebar.current;
    const keydown = (event) => {
      if (event.key === 'Escape') {
        if (previewPath.current) workspace.closeWorkspaceFile();
        else workspace.setWorkspaceFilesOpen(false);
        event.stopPropagation();
      }
      if (event.key !== 'Tab' || !window.matchMedia?.('(max-width: 1100px)').matches) return;
      const items = [...panel.querySelectorAll('button:not(:disabled), select:not(:disabled), summary, a[href]')];
      const first = items[0], last = items.at(-1);
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    panel?.addEventListener('keydown', keydown);
    return () => { panel?.removeEventListener('keydown', keydown); if (previous?.isConnected) previous.focus(); };
  }, [files.open, workspace]);
  if (!state.user || !files.open) return null;
  const parts = files.path.split('/').slice(2).filter(Boolean);
  const empty = !files.entries.length && !files.loading && !files.error;
  return <>
    <div className="workspace-files-backdrop" onClick={() => workspace.setWorkspaceFilesOpen(false)} />
    <aside id="workspaceFileSidebar" ref={sidebar} className="workspace-files-sidebar" aria-label="工作区文件侧栏">
      <header className="workspace-files-header"><div><h2>工作区文件</h2><p>当前对话的工作文件</p></div>
        <button ref={closeButton} className="workspace-files-close" type="button" aria-label="收起工作区文件"
          onClick={() => workspace.setWorkspaceFilesOpen(false)}>
          <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m6 6 8 8M14 6l-8 8" /></svg>
        </button>
      </header>
      {state.filePreview?.path ? <WorkspaceFilePreview key={state.filePreview.path} state={state} workspace={workspace} />
      : !state.threadId ? <div className="workspace-files-empty-state"><FileSymbol directory />
        <strong>文件会出现在这里</strong><p>开始对话后，可在这里查看工作文件。</p></div> : <>
        <nav className="workspace-files-breadcrumbs" aria-label="文件目录">
          <button type="button" disabled={files.loading || !parts.length}
            onClick={() => workspace.loadWorkspaceFiles('/workspace')}>工作区</button>
          {parts.map((part, index) => <React.Fragment key={index}><span aria-hidden="true">/</span>
            <button type="button" disabled={files.loading || index === parts.length - 1}
              onClick={() => workspace.loadWorkspaceFiles('/workspace/' + parts.slice(0, index + 1).join('/'))}>{part}</button>
          </React.Fragment>)}
        </nav>
        <div className="workspace-files-toolbar"><span>文件 <small>{files.loaded ? `${files.entries.length}${files.nextCursor ? '+' : ''}` : '—'}</small></span>
          <button className={`workspace-files-refresh${files.loading ? ' loading' : ''}`} type="button" aria-label="刷新工作区文件"
            disabled={files.loading || state.loggingOut} onClick={() => workspace.loadWorkspaceFiles()}>
            <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M16 8a6 6 0 1 0 0 4M16 3v5h-5" /></svg>
          </button>
        </div>
        <div className="workspace-files-content" aria-busy={files.loading}>
          {files.error && <p className="workspace-files-error" role="alert">{files.error}</p>}
          {files.loading && !files.entries.length && <p className="workspace-files-empty" role="status">正在加载文件…</p>}
          {empty && <div className="workspace-files-empty-state"><FileSymbol directory />
            <strong>{!files.enabled ? '工作区尚未启用' : '暂无工作文件'}</strong>
            <p>{!files.enabled ? '当前未启用工作区文件。'
              : files.initialized ? '这个目录还没有文件。' : '当前对话尚未生成工作文件。'}</p></div>}
          {!!files.entries.length && <ul className="workspace-file-list" aria-label="文件列表">{files.entries.map((entry) => {
            const directory = entry.kind === 'directory';
            const content = <><FileSymbol directory={directory} name={entry.name} />
              <span className="workspace-entry-copy"><strong title={entry.name}>{entry.name}</strong>
                <small>{directory ? '文件夹' : <><span>{fileSize(entry.size_bytes)}</span>
                  {entry.modified_at && <><span aria-hidden="true">·</span><time dateTime={entry.modified_at}>{modifiedAt(entry.modified_at)}</time></>}</>}</small>
              </span>{directory && <svg className="workspace-entry-chevron" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m8 5 5 5-5 5" /></svg>}</>;
            return <li key={entry.path}>{directory
              ? <button className="workspace-file-row" type="button" disabled={files.loading}
                aria-label={`打开文件夹 ${entry.name}`} onClick={() => workspace.loadWorkspaceFiles(entry.path)}>{content}</button>
              : <button className="workspace-file-row" type="button" aria-label={`预览文件 ${entry.name}`}
                onClick={() => workspace.openWorkspaceFile(entry.path)}>{content}<span className="workspace-entry-preview" aria-hidden="true">预览</span></button>}</li>;
          })}</ul>}
          {files.nextCursor && <button className="workspace-files-more" type="button" disabled={files.loading}
            onClick={() => workspace.loadWorkspaceFiles(files.path, true)}>加载更多文件</button>}
        </div>
      </>}
      <SummaryHistory state={state} workspace={workspace} />
      <footer className="workspace-files-footer"><span aria-hidden="true" />任务结束后自动刷新</footer>
    </aside>
  </>;
}
