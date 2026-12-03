import React from 'react';
import { useModal } from './Modal.jsx';

export default function DeleteThreadDialog({ state, workspace }) {
  const { title, deleting, error } = state.threadDeletion;
  const ref = useModal(workspace.closeThreadDeletion);
  return <div className="thread-delete-overlay" role="dialog" aria-modal="true" aria-labelledby="threadDeleteTitle"
    aria-describedby="threadDeleteDescription" ref={ref} onClick={(event) => {
      if (event.target === event.currentTarget) workspace.closeThreadDeletion();
    }}>
    <section className="thread-delete-card" aria-busy={deleting}>
      <h2 id="threadDeleteTitle">删除这段对话？</h2>
      <p className="thread-delete-name" title={title}>{title}</p>
      <p id="threadDeleteDescription">会话消息和上下文将被永久删除，此操作无法撤销。</p>
      {error && <p className="thread-delete-error" role="alert">{error}</p>}
      <div className="thread-delete-actions">
        <button type="button" disabled={deleting} onClick={workspace.closeThreadDeletion}>取消</button>
        <button type="button" className="danger" disabled={deleting} onClick={() => void workspace.deleteThread()}>
          {deleting ? '正在删除…' : '确认删除'}</button>
      </div>
    </section>
  </div>;
}
