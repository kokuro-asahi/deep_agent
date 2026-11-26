import React, { useEffect } from 'react';

function createdAt(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? date.toLocaleString('zh-CN') : '时间未知';
}

export default function SummaryHistory({ state, workspace }) {
  const history = state.summaryHistory;
  useEffect(() => {
    if (state.user?.is_admin && state.workspaceFiles.open && history.open && state.threadId && !state.loggingOut)
      void workspace.loadSummaryHistory();
  }, [workspace, state.user?.user_id, state.user?.is_admin, state.threadId, state.loggingOut,
    state.workspaceFiles.open, history.open, history.refreshVersion]);
  if (!state.user?.is_admin) return null;
  return <section className={`summary-history${history.open ? ' expanded' : ''}`} aria-label="对话摘要">
    <button className="summary-history-toggle" type="button" aria-expanded={history.open}
      aria-controls="summaryHistoryContent" disabled={state.loggingOut}
      onClick={() => workspace.setSummaryHistoryOpen(!history.open)}>
      <span>对话摘要 <small>仅管理员</small></span><span aria-hidden="true">{history.open ? '▾' : '▸'}</span>
    </button>
    {history.open && <div id="summaryHistoryContent" className="summary-history-content" aria-busy={history.loading}>
      {!state.threadId ? <p className="summary-history-hint">选择一个对话后，查看它的历史压缩摘要。</p> : <>
        <div className="summary-history-toolbar">
          <label>上下文版本<select aria-label="摘要上下文版本" value={history.contextVersion}
            onChange={(event) => workspace.loadSummaryHistory(event.target.value)}>
            <option value="">全部版本</option>
            {Array.from({ length: history.currentContextVersion }, (_, i) => history.currentContextVersion - i)
              .map((version) => <option key={version} value={String(version)}>版本 {version}{version === history.currentContextVersion ? '（当前）' : ''}</option>)}
          </select></label>
          <button type="button" disabled={history.loading || state.loggingOut}
            onClick={() => workspace.loadSummaryHistory()}>刷新摘要</button>
        </div>
        <p className="summary-history-hint">按压缩时间从新到旧展示。同一摘要在多个快照中只展示一次。</p>
        {history.error && <p className="workspace-files-error" role="alert">{history.error}</p>}
        {history.loading && !history.entries.length && <p role="status" className="summary-history-hint">正在加载摘要…</p>}
        {history.loaded && !history.loading && !history.error && !history.entries.length
          && <p className="summary-history-hint">{history.contextVersion ? '该版本尚无压缩摘要。' : '当前对话所有版本尚无压缩摘要。'}</p>}
        {history.entries.map((entry) => <details className="summary-history-entry" key={entry.checkpoint_id}>
          <summary><strong>版本 {entry.context_version}</strong><time dateTime={entry.created_at}>{createdAt(entry.created_at)}</time></summary>
          {entry.error ? <p className="workspace-files-error">{entry.error}</p>
            : <div className="summary-history-text">{entry.summary || '摘要正文为空。'}</div>}
          <dl className="summary-history-metadata"><dt>快照 ID</dt><dd>{entry.checkpoint_id}</dd>
            {entry.cutoff_index != null && <><dt>摘要截止位置</dt><dd>{entry.cutoff_index}</dd></>}
            {entry.file_path && <><dt>原始历史归档路径</dt><dd>{entry.file_path}</dd></>}
          </dl>
        </details>)}
        {history.nextCursor && <button className="workspace-files-more" type="button" disabled={history.loading}
          onClick={() => workspace.loadSummaryHistory(history.contextVersion, true)}>加载更早摘要</button>}
      </>}
    </div>}
  </section>;
}
