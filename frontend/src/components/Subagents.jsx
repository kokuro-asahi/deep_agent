import React, { useEffect } from 'react';
import { Artifact } from './Messages.jsx';
import { renderMarkdown } from '../markdown.js';

export const SUBTASK_LABELS = { pending: '排队中', running: '执行中', cancelling: '正在取消',
  completed: '已完成', failed: '失败', cancelled: '已取消' };

export default function Subagents({ state, workspace }) {
  useEffect(() => {
    if (!state.user || !state.threadId || !state.subagentsEnabled || state.loggingOut) return;
    let live = true, timer;
    async function tick() {
      await workspace.refreshSubtasks();
      if (live) timer = setTimeout(tick, 1000);
    }
    void tick();
    return () => { live = false; clearTimeout(timer); };
  }, [workspace, state.threadId, state.user?.user_id, state.subagentsEnabled, state.loggingOut]);
  if (!state.subagentsEnabled || !state.threadId || (!state.subtasks.length && !state.subtaskError)) return null;
  const active = state.subtasks.filter((task) => ['pending', 'running', 'cancelling'].includes(task.status)).length;
  const names = Object.fromEntries(state.subagentTypes.map((agent) => [agent.id, agent.name]));
  return <div className="subagents-slot"><section className="subagents-panel" aria-label="子 agent 任务">
    <header><strong>子 agent 任务{active ? ` · ${active} 项进行中` : ''}</strong>
      <span className="subtask-automation">自动分派与汇总</span></header>
    {state.subtaskError && <p className="subtask-error" role="alert">{state.subtaskError}</p>}
    {!!state.subtasks.length && <div className="subtask-list">{state.subtasks.map((task) => <article className="subtask-card" key={task.task_id}>
        <div className="subtask-heading"><strong>{names[task.agent_name] || task.agent_name}</strong>
          <span className={`subtask-status ${task.status}`}>{SUBTASK_LABELS[task.status] || task.status}</span></div>
        <p className="subtask-instructions">{task.instructions}</p>
        <small>{task.progress}</small>
        {!!task.todos?.length && <ol className="subtask-todos">{task.todos.map((todo, index) => <li key={index}>
          {todo.status === 'completed' ? '✓' : todo.status === 'in_progress' ? '…' : '○'} {todo.content}</li>)}</ol>}
        {task.error && <p className="subtask-error">{task.error}</p>}
        {task.result && <details><summary>查看结果</summary><div className="markdown" dangerouslySetInnerHTML={{ __html: renderMarkdown(task.result) }} /></details>}
        {task.artifacts?.map((artifact, index) => <Artifact key={artifact.artifact_id || index} block={artifact} />)}
      </article>)}</div>}
  </section></div>;
}
